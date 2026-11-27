"""Keep the computer awake while an exploration runs (plan §5.5 "防休眠", only with the user's consent).

Started only when the job's ``params.prevent_sleep`` is true and stopped when the job's workflow
execution ends (completed, paused, cancelled, failed or the server stops):

* macOS: ``caffeinate -i -w <server pid>`` (idle sleep prevented; exits by itself if the server dies);
* Linux: ``systemd-inhibit --what=idle:sleep --mode=block tail --pid=<server pid> -f /dev/null`` when
  ``systemd-inhibit`` is installed (the inhibitor also ends with the server process);
* elsewhere: nothing (logged once).

Closing a laptop lid still suspends the machine; the UI tells the user (plan §5.5).
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import threading

__all__ = ["KeepAwake", "keep_awake_command"]

log = logging.getLogger(__name__)


def keep_awake_command(pid: int | None = None, *, platform: str | None = None) -> list[str] | None:
    """The command that blocks sleep while process ``pid`` lives, or ``None`` if unsupported."""
    pid = os.getpid() if pid is None else pid
    platform = sys.platform if platform is None else platform
    if platform == "darwin":
        exe = shutil.which("caffeinate") or (
            "/usr/bin/caffeinate" if os.path.exists("/usr/bin/caffeinate") else None
        )
        return [exe, "-i", "-w", str(pid)] if exe else None
    if platform.startswith("linux"):
        inhibit = shutil.which("systemd-inhibit")
        tail = shutil.which("tail")
        if inhibit and tail:
            return [
                inhibit,
                "--what=idle:sleep",
                "--who=Orange",
                "--why=Orange exploration window",
                "--mode=block",
                tail,
                f"--pid={pid}",
                "-f",
                "/dev/null",
            ]
    return None


def _clean_env() -> dict[str, str]:
    keep = (
        "PATH",
        "HOME",
        "LANG",
        "LC_ALL",
        "USER",
        "LOGNAME",
        "TMPDIR",
        "XDG_RUNTIME_DIR",
        "DBUS_SESSION_BUS_ADDRESS",
    )
    return {k: os.environ[k] for k in keep if k in os.environ}


class KeepAwake:
    """Keep-awake subprocesses keyed by an owner (the workflow id); start/stop are idempotent."""

    def __init__(self, command: list[str] | None = None) -> None:
        self._command = command
        self._procs: dict[str, subprocess.Popen[bytes]] = {}
        self._lock = threading.Lock()

    def active(self) -> list[str]:
        with self._lock:
            return [key for key, proc in self._procs.items() if proc.poll() is None]

    def start(self, key: str) -> bool:
        """Start blocking sleep for ``key``; False if the platform has no supported tool."""
        with self._lock:
            proc = self._procs.get(key)
            if proc is not None and proc.poll() is None:
                return True
            command = self._command or keep_awake_command()
            if command is None:
                log.info("keep-awake is not supported on this system")
                return False
            try:
                proc = subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    env=_clean_env(),
                    close_fds=True,
                )
            except OSError as exc:
                log.warning("cannot start keep-awake helper: %s", exc)
                return False
            self._procs[key] = proc
            log.info("keep-awake on for %s (pid %s)", key, proc.pid)
            return True

    def stop(self, key: str) -> None:
        with self._lock:
            proc = self._procs.pop(key, None)
        if proc is None:
            return
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:  # pragma: no cover - stubborn helper
                proc.kill()
        log.info("keep-awake off for %s", key)

    def stop_all(self) -> None:
        with self._lock:
            keys = list(self._procs)
        for key in keys:
            self.stop(key)
