"""Component workers: long-lived subprocesses that speak JSON lines (plan §5.16).

A worker is the component runner (``runners/orange_component_runner.py``) started in ``serve`` mode by
the component's own interpreter. It writes ``{"type": "ready", "protocol": 1, …}`` once its model is
loaded, then answers one request per line::

    → {"id": 3, "op": "embed", "texts": ["…"], "kind": "query"}
    ← {"id": 3, "ok": true, "vectors": [[…]]}
    ← {"id": 3, "ok": false, "error": {"type": "ValueError", "message": "…"}}

and exits at ``{"op": "shutdown"}`` or when its stdin closes (a killed server leaves no orphan worker).
Every :class:`~orange_core.components.errors.WorkerFailed` / ``WorkerTimeout`` names its ``phase`` in
``details``: ``"start"`` (the process could not be started, exited or timed out while loading, or greeted
with an error — nothing to do with a request) or ``"request"`` (while answering one request: an
``ok: false`` answer, a crash or a timeout on it, a protocol error). Callers such as the tier-1 PDF
parser tell a broken component from a file it cannot read this way.
The runner points its file descriptor 1 at stderr before importing any library and writes the protocol
to a duplicate, so stray prints cannot corrupt it. stderr goes to ``logs/worker.log``.

:class:`WorkerProcess` serialises requests (one at a time), reads with a timeout, and on a timeout, a
crash or a malformed answer kills the process group and raises; the next request starts a fresh worker.
:class:`WorkerPool` keeps one worker per component for the whole process and stops the ones idle longer
than ``[components] worker_idle_s``; :func:`shutdown_all` stops everything (the server calls it at
shutdown, and it is registered with :mod:`atexit`).
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import selectors
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from orange_core.components.commands import kill_group
from orange_core.components.definitions import RUNNER_PROTOCOL
from orange_core.components.errors import WorkerFailed, WorkerTimeout

__all__ = [
    "LOG_LIMIT_BYTES",
    "RUNNER_SCRIPT",
    "WorkerPool",
    "WorkerProcess",
    "add_shutdown_hook",
    "default_pool",
    "runner_script",
    "shutdown_all",
]

log = logging.getLogger(__name__)

RUNNER_SCRIPT = "orange_component_runner.py"
LOG_LIMIT_BYTES = 5 * 1024 * 1024
_POSIX = os.name == "posix"


def runner_script() -> Path:
    """The runner shipped with this Orange (always the one matching the calling code)."""
    return Path(__file__).resolve().parent / "runners" / RUNNER_SCRIPT


class WorkerProcess:
    """One running component worker (see the module docstring)."""

    def __init__(
        self,
        component: str,
        argv: list[str],
        env: Mapping[str, str],
        log_path: Path,
        *,
        start_timeout: float = 180.0,
    ) -> None:
        self.component = component
        self.argv = list(argv)
        self.env = dict(env)
        self.log_path = log_path
        self.start_timeout = start_timeout
        self.info: dict[str, Any] = {}
        self.last_used = time.monotonic()
        self._proc: subprocess.Popen[bytes] | None = None
        self._buffer = b""
        self._next_id = 0
        self._lock = threading.Lock()
        self.busy = False

    # --- lifecycle ---------------------------------------------------------------------------------
    @property
    def alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _open_log(self) -> Any:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if self.log_path.stat().st_size > LOG_LIMIT_BYTES:
                self.log_path.write_bytes(b"")
        except FileNotFoundError:
            pass
        return open(self.log_path, "ab")

    def _start(self) -> None:
        self._buffer = b""
        with self._open_log() as err:
            try:
                self._proc = subprocess.Popen(
                    self.argv,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=err,
                    env=self.env,
                    bufsize=0,
                    start_new_session=_POSIX,
                )
            except OSError as exc:
                raise WorkerFailed(
                    f"cannot start the {self.component} worker: {exc}",
                    details={
                        "component": self.component,
                        "reason": "start",
                        "phase": "start",
                        "log": str(self.log_path),
                    },
                ) from exc
        try:
            ready = self._read_message(self.start_timeout, starting=True)
        except Exception:
            self._kill()
            raise
        if ready.get("type") != "ready" or ready.get("protocol") != RUNNER_PROTOCOL:
            self._kill()
            error = ready.get("error") if isinstance(ready.get("error"), dict) else {}
            raise WorkerFailed(
                f"the {self.component} worker could not start: {error.get('type') or 'protocol'}: "
                f"{error.get('message') or 'unexpected greeting'}",
                details={
                    "component": self.component,
                    "reason": str(error.get("type") or "protocol"),
                    "phase": "start",
                    "log": str(self.log_path),
                    "message": str(error.get("message") or "")[:500],
                },
            )
        self.info = ready

    def stop(self) -> None:
        """Ask the worker to exit, then make sure it did."""
        with self._lock:
            self._stop_locked()

    def _stop_locked(self) -> None:
        proc = self._proc
        if proc is None:
            return
        if proc.poll() is None:
            try:
                assert proc.stdin is not None
                proc.stdin.write(b'{"op": "shutdown"}\n')
                proc.stdin.close()
            except (OSError, ValueError):
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                kill_group(proc)
                proc.wait()
        self._close_pipes()
        self._proc = None

    def _kill(self) -> None:
        proc = self._proc
        if proc is not None:
            kill_group(proc)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:  # pragma: no cover - defensive
                pass
        self._close_pipes()
        self._proc = None

    def _close_pipes(self) -> None:
        proc = self._proc
        if proc is None:
            return
        for pipe in (proc.stdin, proc.stdout):
            if pipe is not None:
                try:
                    pipe.close()
                except OSError:
                    pass

    # --- requests ----------------------------------------------------------------------------------
    def request(self, op: str, payload: Mapping[str, Any], *, timeout: float) -> dict[str, Any]:
        """Send one request and return the answer (``ok`` answers only; an ``ok: false`` answer raises
        :class:`WorkerFailed` and keeps the worker). Starts the worker when needed."""
        with self._lock:
            self.busy = True
            try:
                if not self.alive:
                    self._start()
                self._next_id += 1
                message = {"id": self._next_id, "op": op, **payload}
                line = (json.dumps(message, ensure_ascii=False) + "\n").encode("utf-8")
                proc = self._proc
                assert proc is not None and proc.stdin is not None
                try:
                    proc.stdin.write(line)
                    proc.stdin.flush()
                except (BrokenPipeError, OSError) as exc:
                    self._kill()
                    raise WorkerFailed(
                        f"the {self.component} worker stopped",
                        details={
                            "component": self.component,
                            "reason": "exited",
                            "phase": "request",
                            "log": str(self.log_path),
                        },
                    ) from exc
                try:
                    answer = self._read_message(timeout)
                except (WorkerFailed, WorkerTimeout):
                    self._kill()
                    raise
                if answer.get("id") != self._next_id:
                    self._kill()
                    raise WorkerFailed(
                        f"the {self.component} worker answered another request",
                        details={
                            "component": self.component,
                            "reason": "protocol",
                            "phase": "request",
                            "log": str(self.log_path),
                        },
                    )
                if not answer.get("ok"):
                    error = answer.get("error") or {}
                    raise WorkerFailed(
                        f"the {self.component} worker failed: {error.get('type')}: {error.get('message')}",
                        details={
                            "component": self.component,
                            "reason": str(error.get("type") or "error"),
                            "phase": "request",
                            "log": str(self.log_path),
                            "message": str(error.get("message") or "")[:500],
                        },
                    )
                return answer
            finally:
                self.busy = False
                self.last_used = time.monotonic()

    def _read_message(self, timeout: float, *, starting: bool = False) -> dict[str, Any]:
        phase = "start" if starting else "request"
        proc = self._proc
        assert proc is not None and proc.stdout is not None
        deadline = time.monotonic() + timeout
        fd = proc.stdout.fileno()
        with selectors.DefaultSelector() as sel:
            sel.register(fd, selectors.EVENT_READ)
            while b"\n" not in self._buffer:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise WorkerTimeout(
                        f"the {self.component} worker did not answer within {timeout:.0f} s",
                        details={
                            "component": self.component,
                            "seconds": round(timeout),
                            "phase": phase,
                            "log": str(self.log_path),
                        },
                    )
                if not sel.select(min(remaining, 1.0)):
                    if proc.poll() is not None:
                        break
                    continue
                chunk = os.read(fd, 1 << 20)
                if not chunk:
                    break
                self._buffer += chunk
        if b"\n" not in self._buffer:
            raise WorkerFailed(
                f"the {self.component} worker exited"
                + (" while loading" if starting else "")
                + (f" (exit code {proc.poll()})" if proc.poll() is not None else ""),
                details={
                    "component": self.component,
                    "reason": "exited",
                    "phase": phase,
                    "log": str(self.log_path),
                },
            )
        line, self._buffer = self._buffer.split(b"\n", 1)
        try:
            data = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise WorkerFailed(
                f"the {self.component} worker sent a malformed line",
                details={
                    "component": self.component,
                    "reason": "protocol",
                    "phase": phase,
                    "log": str(self.log_path),
                },
            ) from exc
        if not isinstance(data, dict):
            raise WorkerFailed(
                f"the {self.component} worker sent a malformed line",
                details={
                    "component": self.component,
                    "reason": "protocol",
                    "phase": phase,
                    "log": str(self.log_path),
                },
            )
        return data


class WorkerPool:
    """One worker per component for the whole process; idle workers are stopped (module docstring)."""

    def __init__(self, idle_s: float = 300.0) -> None:
        self.idle_s = idle_s
        self._workers: dict[str, WorkerProcess] = {}
        self._lock = threading.Lock()
        self._reaper: threading.Thread | None = None
        self._stop = threading.Event()

    def get(self, key: str, factory: Callable[[], WorkerProcess]) -> WorkerProcess:
        with self._lock:
            worker = self._workers.get(key)
            if worker is None:
                worker = factory()
                self._workers[key] = worker
            self._ensure_reaper()
            return worker

    def peek(self, key: str) -> WorkerProcess | None:
        with self._lock:
            return self._workers.get(key)

    def stop(self, key: str) -> None:
        with self._lock:
            worker = self._workers.pop(key, None)
        if worker is not None:
            worker.stop()

    def shutdown_all(self) -> None:
        with self._lock:
            workers = list(self._workers.values())
            self._workers.clear()
        for worker in workers:
            try:
                worker.stop()
            except Exception:  # pragma: no cover - best effort at exit
                log.debug("stopping a component worker failed", exc_info=True)

    def reap_idle(self, now: float | None = None) -> list[str]:
        """Stop the workers idle longer than :attr:`idle_s`; their keys."""
        now = time.monotonic() if now is None else now
        with self._lock:
            idle = [
                key
                for key, worker in self._workers.items()
                if not worker.busy and worker.alive and now - worker.last_used > self.idle_s
            ]
            stopping = [self._workers.pop(key) for key in idle]
        for worker in stopping:
            worker.stop()
        return idle

    def _ensure_reaper(self) -> None:
        if self._reaper is not None and self._reaper.is_alive():
            return
        self._reaper = threading.Thread(target=self._reap_loop, name="orange-component-reaper", daemon=True)
        self._reaper.start()

    def _reap_loop(self) -> None:
        while not self._stop.wait(max(1.0, min(30.0, self.idle_s / 2))):
            try:
                self.reap_idle()
            except Exception:  # pragma: no cover - defensive
                log.debug("reaping idle component workers failed", exc_info=True)


_DEFAULT_POOL = WorkerPool()
_SHUTDOWN_HOOKS: list[Callable[[], None]] = []


def default_pool() -> WorkerPool:
    return _DEFAULT_POOL


def add_shutdown_hook(hook: Callable[[], None]) -> None:
    """Run ``hook`` in :func:`shutdown_all` (GROBID registers the container stop)."""
    if hook not in _SHUTDOWN_HOOKS:
        _SHUTDOWN_HOOKS.append(hook)


def shutdown_all() -> None:
    """Stop every component worker and service of this process."""
    _DEFAULT_POOL.shutdown_all()
    for hook in list(_SHUTDOWN_HOOKS):
        try:
            hook()
        except Exception:  # pragma: no cover - best effort at exit
            log.debug("component shutdown hook failed", exc_info=True)


atexit.register(shutdown_all)
