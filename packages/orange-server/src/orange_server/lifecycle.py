"""Server process lifecycle: instance lock, sockets, ``server.json``, uvicorn, detach / stop / status.

Files under Orange home (``ORANGE_HOME``, default ``~/.orange``):

* ``server.lock`` — held (``filelock``) for the whole life of the server: one server per machine/user;
* ``server.json`` (0600) — ``{pid, host, port, url, socket, token, version, api_version, started_at,
  runtime_mode}``; written once the server accepts connections, removed on shutdown. The CLI reads
  the token from here (it never appears in URLs or logs);
* ``server.sock`` (0600) — unix socket for the CLI (requests use ``Host: orange``). When the path is
  too long for ``AF_UNIX`` the socket is created in a private temporary directory instead and
  ``server.json["socket"]`` says where;
* ``server.port`` — the port of the last start, kept when the server stops;
* ``logs/server.log`` — output of a ``--detach``-ed server.

The TCP socket binds 127.0.0.1 (``port=0`` → the port of the last start if it is free, so that a page that is still
open in the browser finds the server again; else a free port). Non-loopback binds need
``insecure_remote`` (plan §5.17 item 5).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import filelock
import uvicorn
from orange_core.clock import utcnow
from orange_core.paths import ensure_private_dir

from orange_server import API_VERSION, __version__
from orange_server.errors import ServerAlreadyRunning
from orange_server.settings import ServerSettings, apply_privacy_env, is_loopback_host

__all__ = [
    "AccessLogFilter",
    "OrangeServer",
    "ServerThread",
    "bind_tcp",
    "bind_unix",
    "detach",
    "instance_running",
    "last_port_path",
    "lock_path",
    "log_config",
    "logs_dir",
    "read_server_json",
    "server_json_path",
    "server_status",
    "socket_path",
    "stop_server",
    "write_server_json",
]

log = logging.getLogger(__name__)

#: ``sun_path`` is 104 bytes on macOS / BSD and 108 on Linux (including the NUL byte).
MAX_UNIX_PATH = 100
GRACEFUL_SHUTDOWN_S = 3


# ============================================================================================
# paths and server.json
# ============================================================================================


def server_json_path(home: Path) -> Path:
    return home / "server.json"


def lock_path(home: Path) -> Path:
    return home / "server.lock"


def socket_path(home: Path) -> Path:
    return home / "server.sock"


def last_port_path(home: Path) -> Path:
    return home / "server.port"


def logs_dir(home: Path) -> Path:
    return home / "logs"


def write_server_json(home: Path, info: dict[str, Any]) -> Path:
    """Atomically write ``server.json`` with mode 0600 (the temp file is created 0600 too)."""
    ensure_private_dir(home)
    path = server_json_path(home)
    fd, tmp = tempfile.mkstemp(prefix=".server.", suffix=".json", dir=home)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(info, fh, indent=2, sort_keys=True)
            fh.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


def read_server_json(home: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(server_json_path(home).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, UnicodeDecodeError, OSError):
        return None
    return data if isinstance(data, dict) else None


def _remove_server_json(home: Path, pid: int) -> None:
    info = read_server_json(home)
    if info is not None and info.get("pid") not in (pid, None):
        return  # another server's file (should not happen while we hold the lock)
    with contextlib.suppress(FileNotFoundError):
        server_json_path(home).unlink()


def instance_running(home: Path) -> bool:
    """True while some process holds ``server.lock`` (robust against stale ``server.json`` / pid reuse)."""
    path = lock_path(home)
    if not path.exists():
        return False
    probe = filelock.FileLock(str(path), timeout=0)
    try:
        probe.acquire()
    except filelock.Timeout:
        return True
    probe.release()
    return False


# ============================================================================================
# sockets
# ============================================================================================


def bind_tcp(host: str, port: int) -> socket.socket:
    """A bound (not yet listening) TCP socket; ``port=0`` picks a free port."""
    name = "127.0.0.1" if host == "localhost" else host
    family = socket.AF_INET6 if ":" in name else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        if os.name == "posix":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((name, port))
    except BaseException:
        sock.close()
        raise
    return sock


def _last_port(home: Path) -> int:
    """The port of the last start; 0 when it is not known."""
    try:
        port = int(last_port_path(home).read_text(encoding="ascii"))
    except (OSError, ValueError):
        return 0
    return port if 0 < port < 65536 else 0


def _bind_server(settings: ServerSettings) -> socket.socket:
    """The socket of the server: on the port that is set, else on that of the last start if nobody uses it, else on a
    free one. Who listens on all addresses does not stop a bind to one of them, so the port is tried first."""
    host, last = settings.host, 0 if settings.port else _last_port(settings.home)
    if last:
        try:
            socket.create_connection(("127.0.0.1" if host == "localhost" else host, last), timeout=0.5).close()
        except OSError:
            with contextlib.suppress(OSError):
                return bind_tcp(host, last)
    return bind_tcp(host, settings.port)


def unix_sockets_supported() -> bool:
    return os.name == "posix" and hasattr(socket, "AF_UNIX")


def bind_unix(path: Path) -> tuple[socket.socket, Path, Path | None]:
    """Bind a unix socket with mode 0600 at ``path`` (or, if that path is too long, in a private
    temporary directory). Returns ``(socket, actual path, temp dir or None)``. A stale socket file
    is removed first (the caller holds the instance lock, so no live server owns it)."""
    temp_dir: Path | None = None
    if len(os.fsencode(str(path))) > MAX_UNIX_PATH:
        temp_dir = Path(tempfile.mkdtemp(prefix="orange-", dir="/tmp" if Path("/tmp").is_dir() else None))
        os.chmod(temp_dir, 0o700)
        path = temp_dir / "server.sock"
    if path.exists() or path.is_symlink():
        path.unlink()
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old_umask = os.umask(0o177)
    try:
        sock.bind(str(path))
    except BaseException:
        sock.close()
        raise
    finally:
        os.umask(old_umask)
    os.chmod(path, 0o600)
    return sock, path, temp_dir


# ============================================================================================
# logging
# ============================================================================================


class AccessLogFilter(logging.Filter):
    """Drop query strings from uvicorn access-log lines (``/?code=…`` must not reach the log)."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str) and "?" in args[2]:
            record.args = (*args[:2], args[2].split("?", 1)[0] + "?…", *args[3:])
        return True


def log_config(level: str = "INFO") -> dict[str, Any]:
    """``logging.config.dictConfig`` for uvicorn + Orange: redacted, query strings stripped."""
    level = level.upper()
    return {
        "version": 1,
        "disable_existing_loggers": False,
        "filters": {
            "redact": {"()": "orange_core.secrets.RedactingFilter"},
            "access": {"()": "orange_server.lifecycle.AccessLogFilter"},
        },
        "formatters": {
            "default": {"format": "%(asctime)s %(levelname)s %(name)s: %(message)s"},
            "access": {"format": "%(asctime)s %(levelname)s access: %(message)s"},
        },
        "handlers": {
            "default": {
                "class": "logging.StreamHandler",
                "formatter": "default",
                "filters": ["redact"],
                "stream": "ext://sys.stderr",
            },
            "access": {
                "class": "logging.StreamHandler",
                "formatter": "access",
                "filters": ["access", "redact"],
                "stream": "ext://sys.stderr",
            },
        },
        "loggers": {
            "uvicorn": {"handlers": ["default"], "level": level, "propagate": False},
            "uvicorn.error": {"level": level},
            "uvicorn.access": {"handlers": ["access"], "level": level, "propagate": False},
            # httpx logs full request URLs at INFO (an API key may be a query parameter)
            "httpx": {"level": "WARNING"},
            "httpcore": {"level": "WARNING"},
            "dbos": {"level": "WARNING"},
        },
        "root": {"handlers": ["default"], "level": level},
    }


# ============================================================================================
# the server
# ============================================================================================


class _Uvicorn(uvicorn.Server):
    """uvicorn server that reports when it accepts connections and when it has shut down.

    The shutdown hook runs inside uvicorn's signal-capture block: after a SIGTERM uvicorn re-raises
    the signal once ``serve()`` is done, which ends the process before code after ``serve()`` runs.
    """

    def __init__(
        self,
        config: uvicorn.Config,
        on_started: Callable[[], None],
        on_shutdown: Callable[[], None],
        on_stopping: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(config)
        self._on_started = on_started
        self._on_shutdown = on_shutdown
        self._on_stopping = on_stopping

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets)
        if self.started and not self.should_exit:
            self._on_started()

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        if self._on_stopping is not None:  # end long-lived responses (SSE) before uvicorn waits for them
            try:
                self._on_stopping()
            except Exception:
                log.exception("shutdown notification failed")
        try:
            await super().shutdown(sockets)
        finally:
            self._on_shutdown()


@dataclass
class OrangeServer:
    """Lock + sockets + app + uvicorn + ``server.json`` for one server process.

    ``prepare()`` acquires the instance lock (``server.already_running`` if held), binds the sockets
    and builds the app; ``serve()`` runs until shutdown and always cleans up (lock, files, sockets).
    """

    settings: ServerSettings
    enable_jobs: bool = True
    runtime_factory: Callable[[], Any] | None = None
    app_factory: Callable[..., Any] | None = None
    log_level: str = "info"
    configure_logging: bool = True
    unix_socket: bool = True
    app: Any = None
    started: threading.Event = field(default_factory=threading.Event)
    info: dict[str, Any] | None = None
    _lock: filelock.FileLock | None = None
    _tcp: socket.socket | None = None
    _unix: socket.socket | None = None
    _unix_path: Path | None = None
    _unix_tmp: Path | None = None
    _server: _Uvicorn | None = None

    @property
    def home(self) -> Path:
        return self.settings.home

    @property
    def port(self) -> int:
        assert self._tcp is not None
        return int(self._tcp.getsockname()[1])

    @property
    def url(self) -> str:
        host = self.settings.host
        if host in ("0.0.0.0", "::", "localhost"):
            host = "127.0.0.1"
        if ":" in host:
            host = f"[{host}]"
        return f"http://{host}:{self.port}"

    def prepare(self) -> OrangeServer:
        self.settings.check_bind()
        ensure_private_dir(self.home)
        lock = filelock.FileLock(str(lock_path(self.home)), timeout=0)
        try:
            lock.acquire()
        except filelock.Timeout:
            existing = read_server_json(self.home) or {}
            raise ServerAlreadyRunning(
                "an Orange server is already running for this user",
                details={"url": existing.get("url"), "pid": existing.get("pid")},
            ) from None
        self._lock = lock
        with contextlib.suppress(OSError):
            os.chmod(lock_path(self.home), 0o600)
        try:
            # a server killed hard leaves its files behind; we own the lock, so they are stale
            with contextlib.suppress(FileNotFoundError):
                server_json_path(self.home).unlink()
            self._tcp = _bind_server(self.settings)
            if self.unix_socket and unix_sockets_supported():
                self._unix, self._unix_path, self._unix_tmp = bind_unix(socket_path(self.home))
            factory = self.app_factory
            if factory is None:
                from orange_server.app import create_app

                factory = create_app
            self.app = factory(
                self.settings, runtime_factory=self.runtime_factory, enable_jobs=self.enable_jobs
            )
            state = self.app.state.orange
            state.bound_port = self.port
            state.socket_path = str(self._unix_path) if self._unix_path else None
        except BaseException:
            self.cleanup()
            raise
        return self

    def _write_info(self) -> None:
        state = self.app.state.orange
        self.info = {
            "pid": os.getpid(),
            "host": self.settings.host,
            "port": self.port,
            "url": self.url,
            "socket": str(self._unix_path) if self._unix_path else None,
            "token": state.auth.token,
            "version": __version__,
            "api_version": API_VERSION,
            "started_at": utcnow().isoformat(),
            "runtime_mode": self.settings.runtime_mode,
        }
        write_server_json(self.home, self.info)
        with contextlib.suppress(OSError):  # the next start then takes any free port
            last_port_path(self.home).write_text(str(self.port), encoding="ascii")
        self.started.set()
        extra = f" and {self._unix_path}" if self._unix_path else ""
        log.info("Orange server %s listening on %s%s", __version__, self.url, extra)

    def _config(self) -> uvicorn.Config:
        return uvicorn.Config(
            self.app,
            lifespan="on",
            log_config=log_config(self.log_level) if self.configure_logging else None,
            log_level=self.log_level,
            access_log=True,
            proxy_headers=False,
            server_header=False,
            ws="none",
            timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_S,
        )

    async def serve(self) -> None:
        if self.app is None:
            self.prepare()
        sockets = [s for s in (self._tcp, self._unix) if s is not None]
        self._server = _Uvicorn(self._config(), self._write_info, self.cleanup, self._begin_shutdown)
        try:
            await self._server.serve(sockets=sockets)
        finally:
            self.cleanup()

    def _begin_shutdown(self) -> None:
        begin = getattr(getattr(self.app.state, "orange", None), "begin_shutdown", None)
        if callable(begin):
            begin()

    def run(self) -> None:
        asyncio.run(self.serve())

    def request_shutdown(self) -> None:
        if self._server is not None:
            self._server.should_exit = True

    def cleanup(self) -> None:
        _remove_server_json(self.home, os.getpid())
        for sock in (self._tcp, self._unix):
            if sock is not None:
                with contextlib.suppress(OSError):
                    sock.close()
        self._tcp = self._unix = None
        if self._unix_path is not None:
            with contextlib.suppress(FileNotFoundError):
                self._unix_path.unlink()
            self._unix_path = None
        if self._unix_tmp is not None:
            with contextlib.suppress(OSError):
                self._unix_tmp.rmdir()
            self._unix_tmp = None
        if self._lock is not None:
            with contextlib.suppress(Exception):
                self._lock.release()
            self._lock = None
        self.started.clear()


class ServerThread:
    """Run an :class:`OrangeServer` in a background thread (tests, embedding)::

    with ServerThread(settings) as srv:
        httpx.get(srv.url + "/api/version")
    """

    def __init__(self, settings: ServerSettings, **kwargs: Any) -> None:
        kwargs.setdefault("configure_logging", False)
        self.server = OrangeServer(settings, **kwargs)
        self._thread: threading.Thread | None = None
        self._error: BaseException | None = None

    @property
    def url(self) -> str:
        return self.server.url

    def start(self, timeout: float = 30.0) -> ServerThread:
        self.server.prepare()

        def target() -> None:
            try:
                asyncio.run(self.server.serve())
            except BaseException as exc:  # surfaced by start() / stop()
                self._error = exc

        self._thread = threading.Thread(target=target, name="orange-server", daemon=True)
        self._thread.start()
        deadline = time.monotonic() + timeout
        while not self.server.started.wait(0.05):
            if self._error is not None or not self._thread.is_alive() or time.monotonic() > deadline:
                self.stop()
                raise RuntimeError(f"the server did not start: {self._error!r}")
        return self

    def stop(self, timeout: float = 15.0) -> None:
        self.server.request_shutdown()
        if self._thread is not None:
            self._thread.join(timeout)
        self.server.cleanup()

    def __enter__(self) -> ServerThread:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()


# ============================================================================================
# detach / stop / status
# ============================================================================================


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def detach(argv: list[str], home: Path, *, timeout: float = 60.0) -> tuple[int, dict[str, Any] | None]:
    """Start ``python -m orange_server <argv>`` in a new session (output → ``logs/server.log``) and
    wait until it wrote ``server.json``. Returns ``(exit code, server info)``."""
    logs = ensure_private_dir(logs_dir(home))
    log_file = logs / "server.log"
    fd = os.open(log_file, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "ab") as out:
        proc = subprocess.Popen(
            [sys.executable, "-m", "orange_server", *argv],
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
        )
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        info = read_server_json(home)
        if info is not None and info.get("pid") == proc.pid:
            return 0, info
        code = proc.poll()
        if code is not None:
            return (code or 1), None
        time.sleep(0.1)
    return 1, None


def stop_server(home: Path, *, timeout: float = 15.0) -> str:
    """Stop the running server. Returns ``stopped`` | ``not_running`` | ``timeout``."""
    info = read_server_json(home)
    if not instance_running(home):
        if info is not None:  # stale file of a crashed server
            with contextlib.suppress(FileNotFoundError):
                server_json_path(home).unlink()
        return "not_running"
    pid = int((info or {}).get("pid") or 0)
    if not _pid_alive(pid):
        return "timeout"
    os.kill(pid, signal.SIGTERM)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not instance_running(home):
            return "stopped"
        time.sleep(0.1)
    return "timeout"


def server_status(home: Path, *, probe: bool = True) -> dict[str, Any]:
    """``{running, reachable, pid, url, socket, version, api_version, started_at}`` (never the token)."""
    info = read_server_json(home) or {}
    running = instance_running(home)
    out: dict[str, Any] = {
        "running": running,
        "reachable": False,
        **{
            k: info.get(k)
            for k in ("pid", "url", "socket", "version", "api_version", "started_at", "runtime_mode")
        },
    }
    url = info.get("url")
    if running and probe and isinstance(url, str):
        import httpx

        try:
            # trust_env=False: a proxy from the environment (HTTP_PROXY, system settings) must never
            # see — or break — this loopback request
            response = httpx.get(f"{url}/api/version", timeout=3.0, trust_env=False)
            out["reachable"] = response.status_code == 200
        except httpx.HTTPError:
            out["reachable"] = False
    return out


def main_settings(host: str, port: int, insecure_remote: bool) -> ServerSettings:
    apply_privacy_env()
    settings = ServerSettings(host=host, port=port, insecure_remote=insecure_remote)
    if not is_loopback_host(host) and insecure_remote:
        log.warning("listening on %s: anyone who can reach this address can try to connect", host)
    return settings
