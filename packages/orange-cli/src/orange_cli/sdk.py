"""HTTP SDK for the local Orange server (docs/dev/ARCHITECTURE.md §7, docs/dev/API-WEB-EXPECTATIONS.md).

The CLI never imports the server: everything goes through :class:`OrangeClient`.

Connection
----------
``~/.orange/server.json`` (0600, written by the server) describes the running server::

    {"pid": 4242, "port": 51234, "token": "...", "version": "0.1.0", "api_version": 4,
     "socket": "/Users/me/.orange/server.sock"}

Only ``pid``, ``port`` and ``token`` are required; ``socket`` defaults to ``~/.orange/server.sock``.
The client prefers the unix socket (``httpx.HTTPTransport(uds=...)`` with the base URL
``http://orange``) and falls back to TCP ``http://127.0.0.1:<port>`` when the socket is missing or
refuses the connection. Every request carries ``Authorization: Bearer <token>`` and
``X-Orange-Client: cli``. Proxy environment variables are ignored (``trust_env=False``).

Errors
------
Non-2xx responses become :class:`OrangeApiError` built from the envelope
``{"error": {"code", "message", "details"}}`` (FastAPI ``{"detail": ...}`` bodies are tolerated).
Transport failures raise :class:`ServerUnavailable`; a server speaking another API version raises
:class:`ServerIncompatible`.

Starting the server
-------------------
:func:`ensure_server` returns a client for a live, compatible server, spawning
``<sys.executable> -m orange_server --detach`` and waiting up to 15 s when none is running.
Concurrent CLIs serialize the spawn on ``<home>/cache/spawn.lock``; a launcher that loses the start
race to another server (``server.lock`` held / live ``server.json``) keeps waiting for the winner.

A restarted server mints a new token (and may get a new port): on a ``401`` and before every
event-stream reconnect the client re-reads ``server.json`` (:meth:`OrangeClient.refresh_server_info`).

Events
------
:meth:`OrangeClient.stream_events` iterates the workspace SSE stream (``id: <seq>``), resuming with
``Last-Event-ID`` / ``?since=`` after a disconnect and dropping replayed events.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import socket as _socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

import filelock
import httpx
from orange_core.paths import HomePaths, orange_home
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from orange_cli import __version__

__all__ = [
    "ACTIVE_JOB_STATES",
    "API_VERSION",
    "CLIENT_ID",
    "COMPUTE_TEST_TIMEOUT",
    "DEFAULT_START_TIMEOUT",
    "IMPORT_TIMEOUT",
    "TERMINAL_JOB_STATES",
    "UDS_BASE_URL",
    "OrangeApiError",
    "OrangeClient",
    "ServerIncompatible",
    "ServerInfo",
    "ServerUnavailable",
    "SseMessage",
    "check_compatible",
    "ensure_server",
    "error_from_response",
    "parse_sse",
    "pid_alive",
    "probe_server",
    "read_server_info",
    "server_lock_held",
    "spawn_server",
    "stop_server",
    "unwrap_items",
]

log = logging.getLogger(__name__)

#: API major version this client speaks (``GET /api/version`` → ``api_version``), the same number as in
#: ``orange_server`` and ``web/sdk/src/client.ts``. Raise all three in a release whose commands need something the
#: server of the release before does not have: an update leaves a running server as it is.
API_VERSION = 4
CLIENT_ID = "cli"
#: Base URL used over the unix socket (the host part is ignored by the transport).
UDS_BASE_URL = "http://orange"
DEFAULT_START_TIMEOUT = 15.0
#: ``POST /compute/backends/{id}/test`` runs ``ssh`` for up to
#: ``orange_core.compute.ssh.MAX_CHECK_SECONDS`` (620 s: five connections at the largest
#: ``connect_timeout_s`` plus the probe); the client waits a little longer so it sees the server's
#: answer (e.g. ``compute.ssh_timeout`` with its hint) instead of timing out itself.
COMPUTE_TEST_TIMEOUT = 660.0
#: ``POST …/runs:import`` copies and hashes up to 4 GiB before it answers: no read timeout (the
#: server bounds the work by its import limits); connecting still times out after 5 s.
IMPORT_TIMEOUT = httpx.Timeout(None, connect=5.0)
#: ``POST /components/{id}/check`` loads a model (or starts GROBID) before it answers; the server bounds
#: it (``orange_core.components.manager.STEP_TIMEOUTS["verify"]``, 30 min).
COMPONENT_CHECK_TIMEOUT = httpx.Timeout(1900.0, connect=5.0)
SERVER_MODULE = "orange_server"
#: Held by a running server for its whole life (``orange_server.lifecycle.lock_path``).
SERVER_LOCK_NAME = "server.lock"
#: CLI-side lock (under ``<home>/cache``) so that only one CLI spawns a server at a time.
SPAWN_LOCK_NAME = "spawn.lock"

#: Jobs that still need the user or the server: an ``orphaned`` job (its workspace was unreachable when
#: the server recovered it) is not finished — it waits to be resumed or cancelled (and the server
#: refuses a second exploration meanwhile).
ACTIVE_JOB_STATES = frozenset({"pending", "running", "waiting_input", "paused", "orphaned"})
TERMINAL_JOB_STATES = frozenset({"completed", "failed", "cancelled"})

JSON = Any

# Indirections so tests can replace time without sleeping for real.
_sleep: Callable[[float], None] = time.sleep
_monotonic: Callable[[], float] = time.monotonic


# ============================================================================================
# errors
# ============================================================================================


class OrangeApiError(Exception):
    """A failed API call. ``status`` is the HTTP status (0 when no response was received)."""

    default_code = "orange.error"

    def __init__(
        self,
        code: str | None = None,
        message: str = "",
        details: dict[str, Any] | None = None,
        status: int = 0,
    ) -> None:
        self.code = code or self.default_code
        self.message = message or self.code
        self.details = details or {}
        self.status = status
        super().__init__(self.message)

    @property
    def is_conflict(self) -> bool:
        """Stale ``revision`` (optimistic concurrency); other 409s carry their own codes."""
        return self.status == 409 and self.code == "conflict"

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details, "status": self.status}

    def __repr__(self) -> str:
        return f"{type(self).__name__}(code={self.code!r}, status={self.status}, message={self.message!r})"


class ServerUnavailable(OrangeApiError):
    """No server answered (not running, failed to start, connection refused, timeout)."""

    default_code = "cli.server_unavailable"


class ServerIncompatible(OrangeApiError):
    """The running server speaks another API version or requires a newer client."""

    default_code = "cli.server_incompatible"


_DEFAULT_CODES = {
    400: "validation_failed",
    401: "auth.required",  # the server's own 401 code (orange_server/errors.py)
    403: "permission_denied",
    404: "not_found",
    409: "conflict",
    422: "validation_failed",
    423: "workspace.read_only",
}


def error_from_response(resp: httpx.Response) -> OrangeApiError:
    """Build an :class:`OrangeApiError` from a non-2xx response (envelope, ``{detail}`` or text)."""
    status = resp.status_code
    code = _DEFAULT_CODES.get(status, f"http_{status}")
    try:
        text = resp.text
    except (httpx.HTTPError, UnicodeDecodeError):  # pragma: no cover - body unreadable
        text = ""
    body: Any = None
    if text:
        try:
            body = json.loads(text)
        except ValueError:
            body = None
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict) and isinstance(err.get("code"), str):
            details = err.get("details")
            return OrangeApiError(
                err["code"],
                str(err.get("message") or err["code"]),
                details if isinstance(details, dict) else {},
                status,
            )
        if "detail" in body:
            detail = body["detail"]
            message = detail if isinstance(detail, str) else (resp.reason_phrase or f"HTTP {status}")
            return OrangeApiError(code, message, {"detail": detail}, status)
    message = text[:300] if text else (resp.reason_phrase or f"HTTP {status}")
    return OrangeApiError(code, message, {}, status)


# ============================================================================================
# server.json
# ============================================================================================


class ServerInfo(BaseModel):
    """``~/.orange/server.json``. Unknown keys are kept; the token is never shown in ``repr``."""

    model_config = ConfigDict(extra="allow")

    pid: int | None = None
    port: int | None = None
    host: str = "127.0.0.1"
    token: str | None = Field(default=None, repr=False)
    version: str | None = None
    api_version: int | None = None
    socket: str | None = None
    """Unix socket path; ``None`` → ``<home>/server.sock``."""
    url: str | None = None
    """Browser-facing base URL announced by the server (``http://127.0.0.1:<port>``)."""
    runtime_mode: str | None = None
    """``real`` or ``demo``."""

    def tcp_base_url(self) -> str | None:
        """``http://127.0.0.1:<port>`` (wildcard bind addresses are reached via loopback)."""
        if not self.port:
            return None
        host = (self.host or "127.0.0.1").strip()
        if host in ("", "0.0.0.0", "localhost"):
            host = "127.0.0.1"
        elif host == "::":
            host = "::1"
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        return f"http://{host}:{self.port}"


def read_server_info(home: Path | None = None) -> ServerInfo | None:
    """Parse ``server.json`` under ``home``; ``None`` when missing or unreadable."""
    path = HomePaths(Path(home) if home else orange_home(create=False)).server_json
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        log.warning("cannot read %s: %s", path, exc)
        return None
    if not isinstance(data, dict):
        return None
    try:
        return ServerInfo.model_validate(data)
    except ValidationError as exc:
        log.warning("ignoring malformed %s: %s", path, exc.errors(include_url=False)[:3])
        return None


def pid_alive(pid: int | None) -> bool:
    """True if a process with ``pid`` exists (on Windows the HTTP probe decides: always True)."""
    if not pid or pid <= 0:
        return False
    if os.name == "nt":  # pragma: no cover - os.kill(pid, 0) would terminate the process there
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _version_tuple(text: str | None) -> tuple[int, ...]:
    parts: list[int] = []
    for piece in (text or "").split("."):
        digits = ""
        for ch in piece:
            if not ch.isdigit():
                break
            digits += ch
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts)


def check_compatible(version_info: dict[str, Any]) -> None:
    """Raise :class:`ServerIncompatible` unless the server speaks :data:`API_VERSION` and accepts us."""
    api = version_info.get("api_version")
    server_version = str(version_info.get("version") or "?")
    details = {"server_version": server_version, "server_api": api, "client_api": API_VERSION}
    if api != API_VERSION:
        raise ServerIncompatible(
            message=f"server API version {api} is not supported by this CLI (expects {API_VERSION})",
            details=details,
        )
    minimum = version_info.get("min_client_version")
    if minimum and _version_tuple(__version__) < _version_tuple(str(minimum)):
        raise ServerIncompatible(
            "cli.client_too_old",
            f"the server requires orange-cli >= {minimum} (this is {__version__})",
            {**details, "min_client_version": str(minimum), "client_version": __version__},
        )


# ============================================================================================
# SSE
# ============================================================================================


@dataclass
class SseMessage:
    """One dispatched server-sent event."""

    event: str = "message"
    data: str = ""
    id: str | None = None
    retry: int | None = None

    def json(self) -> Any:
        try:
            return json.loads(self.data)
        except ValueError:
            return None


def parse_sse(lines: Iterable[str]) -> Iterator[SseMessage]:
    """Parse ``text/event-stream`` lines (HTML spec): ``data`` lines are joined with ``\\n``,
    comments (``: ping``) are skipped, an incomplete trailing event is discarded."""
    data: list[str] = []
    event: str | None = None
    last_id: str | None = None
    retry: int | None = None
    for raw in lines:
        line = raw.rstrip("\r\n")
        if line == "":
            if data:
                yield SseMessage(event or "message", "\n".join(data), last_id, retry)
            data = []
            event = None
            continue
        if line.startswith(":"):
            continue
        name, sep, value = line.partition(":")
        if sep and value.startswith(" "):
            value = value[1:]
        if name == "data":
            data.append(value)
        elif name == "event":
            event = value
        elif name == "id":
            if "\0" not in value:
                last_id = value
        elif name == "retry" and value.isdigit():
            retry = int(value)


def unwrap_items(body: Any) -> list[Any]:
    """``{"items": [...]}`` or a bare list → list (anything else → ``[]``)."""
    if isinstance(body, list):
        return body
    if isinstance(body, dict):
        items = body.get("items")
        if isinstance(items, list):
            return items
    return []


def _seg(value: str) -> str:
    return quote(str(value), safe="")


def _clean_params(params: dict[str, Any] | None) -> dict[str, Any] | None:
    if not params:
        return None
    out: dict[str, Any] = {}
    for key, value in params.items():
        if value is None:
            continue
        if isinstance(value, bool):
            out[key] = "true" if value else "false"
        elif isinstance(value, (list, tuple)):
            if value:
                out[key] = [str(v) for v in value]
        else:
            out[key] = value
    return out or None


def _drop_none(body: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in body.items() if v is not None}


def _endpoint(info: ServerInfo) -> tuple[Any, ...]:
    """What identifies one server instance for the client (token, address, socket)."""
    return (info.token, info.host, info.port, info.socket, info.pid)


# ============================================================================================
# client
# ============================================================================================


#: Rolling back or moving a cache closes the workspace, copies files and runs git: allow minutes.
_MAINTENANCE_TIMEOUT = httpx.Timeout(600.0, connect=10.0)


class OrangeClient:
    """Synchronous client for the Orange REST + SSE API.

    ``home`` is the Orange home (default ``$ORANGE_HOME`` / ``~/.orange``); ``info`` overrides
    ``server.json``; ``transport`` replaces the network transport (tests).
    """

    def __init__(
        self,
        home: Path | str | None = None,
        *,
        info: ServerInfo | None = None,
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,
        prefer_socket: bool = True,
    ) -> None:
        self.home = Path(home) if home is not None else orange_home(create=False)
        self.paths = HomePaths(self.home)
        self.info = info if info is not None else read_server_info(self.home)
        self.timeout = timeout
        self.prefer_socket = prefer_socket
        self._transport_override = transport
        self._http: httpx.Client | None = None
        #: ``"uds"`` or ``"tcp"`` once connected.
        self.transport_kind: str | None = None
        #: ``GET /version`` body seen by :func:`probe_server`, if any.
        self.server_version: dict[str, Any] | None = None

    # --- lifecycle ---------------------------------------------------------------------------
    def __enter__(self) -> OrangeClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        if self._http is not None:
            self._http.close()
            self._http = None

    def __repr__(self) -> str:
        return f"OrangeClient(home={str(self.home)!r}, transport={self.transport_kind!r})"

    # --- transport ---------------------------------------------------------------------------
    @property
    def socket_path(self) -> Path:
        if self.info is not None and self.info.socket:
            return Path(self.info.socket)
        return self.paths.server_sock

    @property
    def tcp_base_url(self) -> str | None:
        return self.info.tcp_base_url() if self.info is not None else None

    @property
    def web_url(self) -> str | None:
        """Browser-facing URL of the server (always TCP; the server's own ``url`` when announced)."""
        if self.info is not None and self.info.url and self.info.url.startswith(("http://", "https://")):
            return self.info.url.rstrip("/")
        return self.tcp_base_url

    def _uds_usable(self) -> bool:
        return self.prefer_socket and hasattr(_socket, "AF_UNIX") and self.socket_path.exists()

    def _headers(self) -> dict[str, str]:
        headers = {"X-Orange-Client": CLIENT_ID, "User-Agent": f"orange-cli/{__version__}"}
        if self.info is not None and self.info.token:
            headers["Authorization"] = f"Bearer {self.info.token}"
        return headers

    def _build(self, kind: str) -> httpx.Client:
        timeout = httpx.Timeout(self.timeout, connect=min(5.0, self.timeout))
        if kind == "uds":
            transport: httpx.BaseTransport = self._transport_override or httpx.HTTPTransport(
                uds=str(self.socket_path)
            )
            base = UDS_BASE_URL
        else:
            base_url = self.tcp_base_url
            if base_url is None:
                raise ServerUnavailable(message="server.json has no port", details={"home": str(self.home)})
            transport = self._transport_override or httpx.HTTPTransport()
            base = base_url
        self.transport_kind = kind
        return httpx.Client(
            base_url=base, headers=self._headers(), timeout=timeout, transport=transport, trust_env=False
        )

    @property
    def http(self) -> httpx.Client:
        if self._http is None:
            if self.info is None:
                raise ServerUnavailable(message="no server.json", details={"home": str(self.home)})
            self._http = self._build("uds" if self._uds_usable() else "tcp")
        return self._http

    def refresh_server_info(self) -> bool:
        """Re-read ``server.json``; when the server was restarted (new token, port or socket), drop the
        connection so the next request uses the new descriptor. Returns True when something changed."""
        fresh = read_server_info(self.home)
        if fresh is None:
            return False
        current = self.info
        if current is not None and _endpoint(fresh) == _endpoint(current):
            return False
        log.debug("server.json changed (server restarted); reconnecting")
        self.info = fresh
        self.close()
        return True

    def _fallback_to_tcp(self, exc: Exception) -> bool:
        """After a failed unix-socket connect, switch to TCP if a port is known."""
        if self.transport_kind != "uds" or self.tcp_base_url is None:
            return False
        log.debug("unix socket %s unusable (%s); falling back to TCP", self.socket_path, exc)
        self.close()
        self._http = self._build("tcp")
        return True

    @staticmethod
    def _unavailable(exc: httpx.TransportError) -> ServerUnavailable:
        if isinstance(exc, httpx.TimeoutException):
            return ServerUnavailable("cli.timeout", str(exc) or "timeout", {})
        return ServerUnavailable(message=str(exc) or type(exc).__name__)

    def _send(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        url = "/api" + path
        try:
            return self.http.request(method, url, **kwargs)
        except (httpx.ConnectError, OSError) as exc:
            if not self._fallback_to_tcp(exc):
                if isinstance(exc, httpx.TransportError):
                    raise self._unavailable(exc) from exc
                raise ServerUnavailable(message=str(exc)) from exc
        except httpx.TransportError as exc:
            raise self._unavailable(exc) from exc
        try:
            return self.http.request(method, url, **kwargs)
        except httpx.TransportError as exc:
            raise self._unavailable(exc) from exc

    def request(
        self,
        method: str,
        path: str,
        *,
        json_body: Any = None,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: httpx.Timeout | float | None = None,
    ) -> Any:
        """Send ``method /api<path>``; returns parsed JSON, text (non-JSON bodies) or ``None`` (204).

        ``timeout`` replaces the client's timeout for this request (``None`` = the client's)."""
        kwargs: dict[str, Any] = {}
        if timeout is not None:
            kwargs["timeout"] = timeout if isinstance(timeout, httpx.Timeout) else httpx.Timeout(
                timeout, connect=min(5.0, timeout)
            )
        if json_body is not None:
            kwargs["json"] = json_body
        cleaned = _clean_params(params)
        if cleaned:
            kwargs["params"] = cleaned
        if headers:
            kwargs["headers"] = headers
        resp = self._send(method, path, **kwargs)
        if resp.status_code == 401 and self.refresh_server_info():
            resp = self._send(method, path, **kwargs)  # the server restarted with a new token
        if resp.status_code >= 400:
            raise error_from_response(resp)
        if resp.status_code == 204 or not resp.content:
            return None
        ctype = resp.headers.get("content-type", "")
        if "json" in ctype:
            try:
                return resp.json()
            except ValueError:
                return resp.text
        return resp.text

    def _get(self, path: str, **params: Any) -> Any:
        return self.request("GET", path, params=params)

    def _post(self, path: str, body: Any = None, *, timeout: httpx.Timeout | float | None = None) -> Any:
        return self.request("POST", path, json_body={} if body is None else body, timeout=timeout)

    # --- meta & auth -------------------------------------------------------------------------
    def version(self) -> dict[str, Any]:
        """``GET /version`` → ``{name, version, api_version, min_client_version}`` (no auth needed)."""
        return self._get("/version")

    def create_auth_code(self) -> dict[str, Any]:
        """``POST /auth/code`` → ``{code, expires_in?, url?}``: one-time code for ``orange web``."""
        return self._post("/auth/code")

    def doctor(self, workspace: str | None = None, *, locale: str | None = None) -> dict[str, Any]:
        """``GET /doctor`` → ``{checks: [{id, status, message, code, details}]}`` (messages in ``locale``)."""
        return self._get("/doctor", workspace=workspace, locale=locale)

    # --- app settings ----------------------------------------------------------------------------
    def get_app_config(self) -> dict[str, Any]:
        """``GET /config`` → the app settings (``~/.orange/config.toml``) as JSON, never secrets."""
        return self._get("/config")

    def patch_app_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        """``PATCH /config`` (deep merge, ``None`` resets a key) → the updated app settings. The server
        saves ``config.toml`` and refreshes its own copy, so this works while it runs."""
        return self.request("PATCH", "/config", json_body=patch)

    # --- workspaces ----------------------------------------------------------------------------
    def list_workspaces(self) -> list[dict[str, Any]]:
        return unwrap_items(self._get("/workspaces"))

    def open_workspace(
        self, path: str | Path, *, init: bool = False, name: str | None = None, locale: str | None = None
    ) -> dict[str, Any]:
        """``POST /workspaces`` (open-or-init) → WorkspaceRef ``{id, name, path, ...}``."""
        body = _drop_none({"path": str(path), "init": init, "name": name, "locale": locale})
        return self._post("/workspaces", body)

    def workspace_summary(self, ws: str) -> dict[str, Any]:
        """Counts by status, open questions, running jobs, budget, ``last_seq``."""
        return self._get(f"/workspaces/{_seg(ws)}")

    def remove_workspace(
        self, ws: str, *, path: str | None = None, cancel_jobs: bool = False
    ) -> dict[str, Any]:
        """``DELETE /workspaces/{ws}`` → ``{id, name, path, missing, home_cache, cancelled_jobs}``."""
        return self.request(
            "DELETE",
            f"/workspaces/{_seg(ws)}",
            params={"path": path, "cancel_jobs": cancel_jobs},
            timeout=_MAINTENANCE_TIMEOUT,
        )

    def get_config(self, ws: str) -> dict[str, Any]:
        return self._get(f"/workspaces/{_seg(ws)}/config")

    def patch_config(self, ws: str, patch: dict[str, Any]) -> dict[str, Any]:
        """JSON merge patch of ``orange.toml`` (``None`` resets a key to its default)."""
        return self.request("PATCH", f"/workspaces/{_seg(ws)}/config", json_body=patch)

    def reload_config(self, ws: str) -> dict[str, Any]:
        """``POST /config/reload`` → ``{changed, config, stale_points}``: take in a hand edit of
        ``orange.toml``."""
        return self._post(f"/workspaces/{_seg(ws)}/config/reload", {})
    # --- cache location, version history ----------------------------------------------------------
    def cache_info(self, ws: str) -> dict[str, Any]:
        """``GET /workspaces/{ws}/cache`` → ``{location: workspace|home, path, size_bytes, storage_warnings}``."""
        return self._get(f"/workspaces/{_seg(ws)}/cache")

    def move_cache(self, ws: str, to: str) -> dict[str, Any]:
        """``POST /workspaces/{ws}/cache/move`` (``to``: ``home`` | ``workspace``); refused while a job is
        active (409 ``workspace.jobs_active``)."""
        return self._post(f"/workspaces/{_seg(ws)}/cache/move", {"to": to}, timeout=_MAINTENANCE_TIMEOUT)

    def history(self, ws: str, *, limit: int = 50, skip: int = 0) -> dict[str, Any]:
        """``GET /workspaces/{ws}/history`` → ``{status, items: [{commit, short, at, subject, reasons}],
        has_more, hide_git}`` (newest first)."""
        return self._get(f"/workspaces/{_seg(ws)}/history", limit=limit, skip=skip)

    def history_version(self, ws: str, version: str) -> dict[str, Any]:
        """``GET /workspaces/{ws}/history/{version}`` → what a rollback would change (``blockers``,
        ``changed_files``, ``can_rollback``)."""
        return self._get(f"/workspaces/{_seg(ws)}/history/{_seg(version)}")

    def rollback(self, ws: str, version: str) -> dict[str, Any]:
        """``POST /workspaces/{ws}/history/{version}/rollback`` (confirmed) → ``{to_commit, before_commit,
        jobs_marked, changed_total, last_seq}``."""
        return self._post(
            f"/workspaces/{_seg(ws)}/history/{_seg(version)}/rollback",
            {"confirm": True},
            timeout=_MAINTENANCE_TIMEOUT,
        )

    # --- direction -----------------------------------------------------------------------------
    def get_direction(self, ws: str) -> dict[str, Any]:
        return self._get(f"/workspaces/{_seg(ws)}/direction")

    def put_direction(self, ws: str, text: str, revision: int) -> dict[str, Any]:
        return self.request(
            "PUT", f"/workspaces/{_seg(ws)}/direction", json_body={"text": text, "revision": revision}
        )

    def scan_direction(self, ws: str, *, models: dict[str, Any] | None = None) -> dict[str, Any]:
        """Start the domain-scan job → Job (``models``: task-level routing, plan §5.7)."""
        return self._post(f"/workspaces/{_seg(ws)}/direction/scan", _drop_none({"models": models or None}))

    def select_subdirections(self, ws: str, ids: list[str], revision: int) -> dict[str, Any]:
        return self._post(
            f"/workspaces/{_seg(ws)}/direction/subdirections", {"selected": list(ids), "revision": revision}
        )

    # --- points --------------------------------------------------------------------------------
    def list_points(
        self,
        ws: str,
        *,
        status: str | list[str] | None = None,
        origin: str | None = None,
        archived: bool | None = None,
    ) -> list[dict[str, Any]]:
        return unwrap_items(
            self._get(f"/workspaces/{_seg(ws)}/points", status=status, origin=origin, archived=archived)
        )

    def get_point(self, ws: str, pid: str) -> dict[str, Any]:
        return self._get(f"/workspaces/{_seg(ws)}/points/{_seg(pid)}")

    def add_point(
        self,
        ws: str,
        idea: str,
        *,
        title: str | None = None,
        hypothesis: str | None = None,
        method: str | None = None,
        dataset: str | None = None,
        datasets: list[str] | None = None,
        papers: list[str] | None = None,
        pdfs: list[dict[str, str]] | None = None,
        venue: str | None = None,
        draft: bool | None = None,
    ) -> dict[str, Any]:
        """``POST /points`` → the point (+ ``draft_job`` when ``draft``). ``pdfs``: ``{path}`` (a PDF on
        this machine, read by the local server) or ``{name, content_base64}``."""
        body = _drop_none(
            {
                "idea": idea,
                "title": title,
                "hypothesis": hypothesis,
                "method": method,
                "dataset": dataset,
                "datasets": list(datasets) if datasets else None,
                "papers": list(papers) if papers else None,
                "pdfs": list(pdfs) if pdfs else None,
                "venue": venue,
                "draft": draft,
            }
        )
        return self._post(f"/workspaces/{_seg(ws)}/points", body)

    def confirm_point(
        self, ws: str, pid: str, revision: int | None = None, patch: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """``POST /points/{pid}/confirm {revision?, patch?}``: confirm a card draft (stale revision → 409)."""
        body = _drop_none({"revision": revision, "patch": patch or None})
        return self._post(f"/workspaces/{_seg(ws)}/points/{_seg(pid)}/confirm", body)

    def import_points(
        self,
        ws: str,
        *,
        path: str | None = None,
        text: str | None = None,
        name: str | None = None,
        venue: str | None = None,
        max_points: int | None = None,
    ) -> dict[str, Any]:
        """``POST /points:import`` (notes or a PDF by ``path``, or pasted ``text``) → the ``draft`` Job."""
        body = _drop_none(
            {"path": path, "text": text, "name": name, "venue": venue, "max_points": max_points}
        )
        return self._post(f"/workspaces/{_seg(ws)}/points:import", body)

    def edit_point(self, ws: str, pid: str, revision: int, fields: dict[str, Any]) -> dict[str, Any]:
        """``PATCH /points/{pid}`` with ``{revision, <field>: value, ...}`` (stale revision → 409)."""
        return self.request(
            "PATCH", f"/workspaces/{_seg(ws)}/points/{_seg(pid)}", json_body={**fields, "revision": revision}
        )

    def point_action(
        self,
        ws: str,
        pid: str,
        action: str,
        revision: int,
        *,
        reason: str | None = None,
        direction_confirmed: bool | None = None,
        primary_venue: str | None = None,
        stage: str | None = None,
        confirm: bool | None = None,
        negative_memory: bool | None = None,
    ) -> dict[str, Any] | None:
        """``POST /points/{pid}/{verify|select|start_work|advance_stage|complete|archive|restore|purge|
        pin|unpin|pause|resume}`` (``purge``: 204 → ``None``)."""
        body = _drop_none(
            {
                "revision": revision,
                "reason": reason,
                "direction_confirmed": direction_confirmed,
                "primary_venue": primary_venue,
                "stage": stage,
                "confirm": confirm,
                "negative_memory": negative_memory,
            }
        )
        return self._post(f"/workspaces/{_seg(ws)}/points/{_seg(pid)}/{_seg(action)}", body)

    def judgement(self, ws: str) -> dict[str, Any]:
        """``GET /judgement`` → ``{enabled, passed_on: {lines: [{text, ids, source}], count, left_out}, withheld:
        [{text, ids, source}], imported: {ratings, reasons, mine} | None, ratings: [{id, title, changed, rating}],
        table: {target, n, rows, excluded}}``: what an exploration started now would tell the explorers about
        the user's opinions, the user's ratings, and the blind ones next to Orange's conclusions."""
        return self._get(f"/workspaces/{_seg(ws)}/judgement")

    def withhold_note(self, ws: str, ids: list[str], withheld: bool = True) -> dict[str, Any]:
        """``POST /judgement:withhold``: do not pass on the sentences about these points (or do) → as
        :meth:`judgement`."""
        return self._post(f"/workspaces/{_seg(ws)}/judgement:withhold", {"ids": list(ids), "withheld": withheld})

    def claim_judgement(self, ws: str, mine: bool) -> dict[str, Any]:
        """``POST /judgement:claim``: whose the opinions from before an import are → as :meth:`judgement`."""
        return self._post(f"/workspaces/{_seg(ws)}/judgement:claim", {"mine": mine})

    def next_rating(self, ws: str) -> dict[str, Any]:
        """``GET /ratings/next`` → ``{job_id, done, size, pid, digest, ticket, card, score_seen, seen_on}``: the
        research point to rate next, without anything Orange thinks of it (``pid`` … ``seen_on`` are ``None``: nothing
        waits)."""
        return self._get(f"/workspaces/{_seg(ws)}/ratings/next")

    def skip_rating(self, ws: str, pid: str | None = None, *, rest_of: str | None = None) -> dict[str, Any]:
        """``POST /ratings:skip``: do not offer ``pid`` again, or the rest of the set of the exploration
        ``rest_of`` → as :meth:`next_rating`."""
        body = {"pid": pid} if pid is not None else {"rest": True, "job_id": rest_of}
        return self._post(f"/workspaces/{_seg(ws)}/ratings:skip", body)

    def rate_point(
        self,
        ws: str,
        pid: str,
        answer: str,
        *,
        digest: str,
        seen_before: bool,
        ticket: str | None = None,
        reason: str | None = None,
        known_work: str | None = None,
    ) -> dict[str, Any]:
        """``POST /points/{pid}/rating`` → ``{rating, orange, point}``. ``digest`` names the text that was read;
        the answer is blind only with the ``ticket`` of :meth:`next_rating` and ``seen_before`` false."""
        body = {
            "answer": answer, "digest": digest, "seen_before": seen_before, "ticket": ticket, "reason": reason,
            "known_work": known_work,
        }
        return self._post(f"/workspaces/{_seg(ws)}/points/{_seg(pid)}/rating", body)

    def mark_fix(
        self, ws: str, pid: str, defect_id: str, *, done: bool, revision: int | None = None
    ) -> dict[str, Any]:
        """Tick or reopen a to-do item and return the updated point."""
        body = _drop_none({"done": done, "revision": revision})
        return self._post(f"/workspaces/{_seg(ws)}/points/{_seg(pid)}/fixes/{_seg(defect_id)}", body)

    def review_score(
        self, ws: str, pid: str, dimension: str, *, note: str, value: float | None = None, revision: int | None = None
    ) -> dict[str, Any]:
        """``POST /points/{pid}/scores/{dimension}/review {revision?, value?, note}`` → the point."""
        body = _drop_none({"revision": revision, "value": value, "note": note})
        return self._post(f"/workspaces/{_seg(ws)}/points/{_seg(pid)}/scores/{_seg(dimension)}/review", body)

    def record_evidence(self, ws: str, pid: str, body: Mapping[str, Any]) -> dict[str, Any]:
        """``POST /points/{pid}/evidence`` (``dry_run: true``: the preview, nothing written; else the
        point plus ``assessment``). Send ``revision`` and ``plan_seq`` of the preview: a point or
        plan that has changed since is a conflict."""
        return self._post(f"/workspaces/{_seg(ws)}/points/{_seg(pid)}/evidence", dict(body))

    # --- experiment plans ----------------------------------------------------------------------
    # every call below answers with the view of ``GET …/plan`` (``orange_server.routes.plans``)
    def _plan(self, ws: str, pid: str, action: str = "") -> str:
        return f"/workspaces/{_seg(ws)}/points/{_seg(pid)}/plan{action}"

    def get_plan(self, ws: str, pid: str, *, version: int | None = None) -> dict[str, Any]:
        """``GET /points/{pid}/plan``: the draft, the locked versions and the results beside the plan. Writes
        nothing."""
        return self._get(self._plan(ws, pid), version=version)

    def save_plan(self, ws: str, pid: str, plan: Mapping[str, Any] | None, *, draft_seq: int) -> dict[str, Any]:
        """``PUT /points/{pid}/plan``: the whole draft, complete or not (``None``: discard it)."""
        body = {"plan": None if plan is None else dict(plan), "draft_seq": draft_seq}
        return self.request("PUT", self._plan(ws, pid), json_body=body)

    def lock_plan(
        self,
        ws: str,
        pid: str,
        *,
        draft_seq: int,
        plan_seq: int,
        plan: Mapping[str, Any] | None = None,
        reason: str = "",
        count_earlier_runs: bool = False,
    ) -> dict[str, Any]:
        """``POST /points/{pid}/plan/lock``: lock ``plan``, or the draft, as the next version."""
        body = {
            "plan": None if plan is None else dict(plan), "reason": reason, "count_earlier_runs": count_earlier_runs,
            "draft_seq": draft_seq, "plan_seq": plan_seq,
        }  # fmt: skip
        return self._post(self._plan(ws, pid, "/lock"), body)

    def match_plan(
        self,
        ws: str,
        pid: str,
        *,
        plan_seq: int,
        runs: Mapping[str, Any] | None = None,
        values: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """``POST /points/{pid}/plan/match``: what runs are in the plan, and which values its metrics are. Every
        entry replaces what was said about that run or metric before; ``None`` forgets it."""
        body = {"runs": dict(runs or {}), "values": dict(values or {}), "plan_seq": plan_seq}
        return self._post(self._plan(ws, pid, "/match"), body)

    def judge_plan(self, ws: str, pid: str, verdict: str | None, *, note: str = "") -> dict[str, Any]:
        """``POST /points/{pid}/plan/verdict``: ``reached``, ``not_reached``, ``unclear`` or ``None``."""
        return self._post(self._plan(ws, pid, "/verdict"), {"verdict": verdict, "note": note})

    def export_plan(
        self, ws: str, pid: str, *, version: int | None = None, draft: bool = False, locale: str | None = None
    ) -> str:
        """``GET /points/{pid}/plan/export``: the sheet as Markdown."""
        return self._get(self._plan(ws, pid, "/export"), version=version, draft=draft or None, locale=locale)

    def list_ledger(self, ws: str, *, point: str | None = None, limit: int = 2000) -> list[dict[str, Any]]:
        """Read all matching entries, using ``limit`` as the page size."""
        items: list[dict[str, Any]] = []
        while True:
            body = self._get(f"/workspaces/{_seg(ws)}/ledger", point=point, limit=limit, offset=len(items))
            page = unwrap_items(body)
            items.extend(page)
            total = body.get("total") if isinstance(body, dict) else None
            if not page or not isinstance(total, int) or len(items) >= total:
                return items

    def rescore_points(
        self, ws: str, ids: list[str] | None = None, *, dry_run: bool = False, budget: float | None = None
    ) -> dict[str, Any]:
        """``POST /points:rescore {ids?, dry_run, budget?}`` → Job (``dry_run``: ``{estimate, point_ids,
        skipped}``)."""
        body = _drop_none({"ids": list(ids) if ids else None, "dry_run": dry_run, "budget": budget})
        return self._post(f"/workspaces/{_seg(ws)}/points:rescore", body)

    def assess_points(
        self,
        ws: str,
        ids: list[str],
        *,
        targets: list[str] | None = None,
        budget: float | None = None,
        models: dict[str, Any] | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """``POST /points:assess {ids, targets?, budget?, models?, dry_run}`` → Job (``dry_run``:
        ``{point_ids, skipped, targets: {pid: [ids]}}``)."""
        body = _drop_none(
            {
                "ids": list(ids),
                "targets": list(targets) if targets else None,
                "budget": budget,
                "models": models or None,
                "dry_run": dry_run or None,
            }
        )
        return self._post(f"/workspaces/{_seg(ws)}/points:assess", body)

    def sync_point(self, ws: str, pid: str) -> dict[str, Any]:
        """``POST /points/{pid}/sync`` → ``{result: {point_id, patch, conflicts, missing_fields, ...},
        point}``: the server imports the edited sections of ``point.md`` (nothing is written on
        conflicts) and rewrites the view afterwards."""
        return self._post(f"/workspaces/{_seg(ws)}/points/{_seg(pid)}/sync")

    def batch_verify(
        self,
        ws: str,
        ids: list[str],
        depth: str | None = None,
        *,
        models: dict[str, Any] | None = None,
        revise: bool = False,
    ) -> dict[str, Any]:
        """``POST /points:verify {ids, depth?, revise?, models?}`` → Job."""
        return self._post(
            f"/workspaces/{_seg(ws)}/points:verify",
            _drop_none(
                {
                    "ids": list(ids),
                    "depth": depth,
                    "revise": True if revise else None,
                    "models": models or None,
                }
            ),
        )

    def list_orphaned_jobs(self) -> list[dict[str, Any]]:
        """``GET /jobs/orphaned`` → jobs whose workspace was unreachable when the server recovered them."""
        return unwrap_items(self._get("/jobs/orphaned"))

    def decide_orphaned_job(self, ws: str, job_id: str, decision: str) -> dict[str, Any]:
        """``POST /jobs/orphaned/{ws}/{jid}/{resume|abandon}`` → the orphan entry."""
        return self._post(f"/jobs/orphaned/{_seg(ws)}/{_seg(job_id)}/{_seg(decision)}", {})

    # --- questions -----------------------------------------------------------------------------
    def list_questions(self, ws: str, status: str = "open") -> list[dict[str, Any]]:
        return unwrap_items(self._get(f"/workspaces/{_seg(ws)}/questions", status=status))

    def answer_question(
        self, ws: str, qid: str, answer: str, option_index: int | None = None
    ) -> dict[str, Any]:
        """``option_index`` is 0-based."""
        body = _drop_none({"answer": answer, "option_index": option_index})
        return self._post(f"/workspaces/{_seg(ws)}/questions/{_seg(qid)}/answer", body)

    # --- jobs ----------------------------------------------------------------------------------
    def list_jobs(self, ws: str, kind: str | None = None) -> list[dict[str, Any]]:
        return unwrap_items(self._get(f"/workspaces/{_seg(ws)}/jobs", kind=kind))

    def start_job(self, ws: str, kind: str, params: dict[str, Any]) -> dict[str, Any]:
        return self._post(f"/workspaces/{_seg(ws)}/jobs", {"kind": kind, "params": params})

    def get_job(self, ws: str, jid: str) -> dict[str, Any]:
        return self._get(f"/workspaces/{_seg(ws)}/jobs/{_seg(jid)}")

    def control_job(self, ws: str, jid: str, control: str) -> dict[str, Any]:
        """``control`` ∈ ``pause | resume | cancel``."""
        return self._post(f"/workspaces/{_seg(ws)}/jobs/{_seg(jid)}/{_seg(control)}")

    def job_report(self, ws: str, jid: str) -> str:
        """Markdown report (``text/markdown`` or JSON ``{markdown}``)."""
        body = self.request(
            "GET",
            f"/workspaces/{_seg(ws)}/jobs/{_seg(jid)}/report",
            headers={"Accept": "text/markdown, text/plain, application/json"},
        )
        if isinstance(body, dict):
            return str(body.get("markdown") or body.get("text") or "")
        return body or ""

    # --- venues & budget -----------------------------------------------------------------------
    def venues(self, ws: str, *, locale: str | None = None) -> dict[str, Any]:
        """``{profiles: [{id, slug, name, kind, system, tier, systems, ...}], targets: [{id, priority,
        profile_id, weight_profile}], ...}``; profile names in ``locale``."""
        return self._get(f"/workspaces/{_seg(ws)}/venues", locale=locale)

    def venue_lists(self, *, locale: str | None = None) -> dict[str, Any]:
        """``GET /venues/imports`` → ``{items: [{key, system, label, edition, count, sources, licenses,
        retrieved_at, attributions, attribution_texts, unconfirmed, custom}], downloads: {ccf, doaj},
        official_pages: {ccf}}``."""
        return self._get("/venues/imports", locale=locale)

    def import_venue_list(self, body: dict[str, Any], *, locale: str | None = None) -> dict[str, Any]:
        """``POST /venues/imports`` (``{path | content_base64, system, edition, source, license,
        venue_type, tier, workspace}``) → ``{results, items}``. No read timeout: large exports take a moment."""
        return self.request("POST", "/venues/imports", json_body=body, params={"locale": locale}, timeout=IMPORT_TIMEOUT)

    def import_ccf_file(
        self, content_base64: str, *, workspace: str | None = None, locale: str | None = None
    ) -> dict[str, Any]:
        """``POST /venues/imports/ccf`` (the official CCF list as a PDF the user saved, base64; no path,
        no file name) → ``{results, report, items}``. No read timeout: parsing the PDF takes a moment."""
        body = {"content_base64": content_base64, **({"workspace": workspace} if workspace else {})}
        return self.request(
            "POST", "/venues/imports/ccf", json_body=body, params={"locale": locale}, timeout=IMPORT_TIMEOUT
        )

    def remove_venue_list(self, key: str, *, locale: str | None = None) -> dict[str, Any]:
        """``DELETE /venues/imports/{key}`` → ``{removed}``."""
        return self.request("DELETE", f"/venues/imports/{_seg(key)}", params={"locale": locale})

    def venue_ranks(self, query: str, *, systems: str | None = None, locale: str | None = None) -> dict[str, Any]:
        """``GET /venues/ranks`` → ``{items: [...], attributions: [...]}``."""
        return self._get("/venues/ranks", q=query, systems=systems, locale=locale)

    def download_venue_list(
        self, which: str, *, workspace: str | None = None, locale: str | None = None
    ) -> dict[str, Any]:
        """``POST /venues/downloads/{ccf|doaj}`` → ``{results, items, report?}``. No read timeout."""
        body = {"workspace": workspace} if workspace else {}
        return self.request(
            "POST", f"/venues/downloads/{_seg(which)}", json_body=body, params={"locale": locale}, timeout=IMPORT_TIMEOUT
        )

    def venue_facts(self, query: str, *, workspace: str | None = None, locale: str | None = None) -> dict[str, Any]:
        """``GET /venues/facts`` → ``{facts, imported_ranks, doaj, attributions}``."""
        return self._get("/venues/facts", q=query, workspace=workspace, locale=locale)

    def budget(self, ws: str, by: str | None = None) -> dict[str, Any]:
        """``{currency, limit, spent, by_role, by_stage, by_point, ...}``; ``by`` asks for one breakdown."""
        return self._get(f"/workspaces/{_seg(ws)}/budget", by=by)

    def budget_report(self, ws: str, *, job: str | None = None, since: str | None = None) -> dict[str, Any]:
        """``GET /budget/report?job=&since=``: cost baseline (P50 / P90 per point, verification and
        stage, the verification target check)."""
        return self._get(f"/workspaces/{_seg(ws)}/budget/report", job=job, since=since)

    def raise_budget(
        self, ws: str, amount: float, *, job_id: str | None = None, point_id: str | None = None
    ) -> dict[str, Any]:
        """``POST /budget/raise {amount, scope: project|job|point, scope_id?}`` (amount in project
        currency; a point raise also resumes the point if its budget had paused it: ``resumed_points``)."""
        scope = "point" if point_id else "job" if job_id else "project"
        body = _drop_none({"amount": amount, "scope": scope, "scope_id": point_id or job_id})
        return self._post(f"/workspaces/{_seg(ws)}/budget/raise", body)

    # --- models, providers, APIs ---------------------------------------------------------------
    def list_models(self, provider: str | None = None) -> list[dict[str, Any]]:
        return unwrap_items(self._get("/models", provider=provider))

    def get_routing(self, workspace: str | None = None) -> dict[str, Any]:
        return self._get("/models/routing", workspace=workspace)

    def put_routing(
        self,
        scope: str,
        roles: dict[str, str | None],
        *,
        workspace: str | None = None,
        fallbacks: dict[str, list[str] | None] | None = None,
        panels: dict[str, list[str] | None] | None = None,
    ) -> dict[str, Any]:
        body = _drop_none(
            {"scope": scope, "workspace": workspace, "roles": roles, "fallbacks": fallbacks, "panels": panels}
        )
        return self.request("PUT", "/models/routing", json_body=body)

    def list_providers(self) -> list[dict[str, Any]]:
        return unwrap_items(self._get("/providers"))

    def add_provider(
        self,
        provider_id: str,
        *,
        kind: str | None = None,
        preset: str | None = None,
        base_url: str | None = None,
        region: str | None = None,
        label: str | None = None,
        api_key: str | None = None,
        self_hosted: bool | None = None,
        price_multiplier: float | None = None,
    ) -> dict[str, Any]:
        """The key is sent once and stored in the keyring by the server; it is never echoed."""
        body = _drop_none(
            {
                "id": provider_id,
                "kind": kind,
                "preset": preset,
                "base_url": base_url,
                "region": region,
                "label": label,
                "api_key": api_key,
                "self_hosted": self_hosted or None,
                "price_multiplier": price_multiplier,
            }
        )
        return self._post("/providers", body)

    def set_provider_self_hosted(self, provider_id: str, self_hosted: bool) -> dict[str, Any]:
        """``PUT /providers/{id}/self_hosted`` — "I run this model server myself"."""
        return self.request(
            "PUT", f"/providers/{_seg(provider_id)}/self_hosted", json_body={"self_hosted": self_hosted}
        )

    # --- privacy (plan §5.18) ---------------------------------------------------------------------
    def get_permissions(self, workspace: str | None = None) -> dict[str, Any]:
        """``GET /permissions`` — the chat agent's permission settings (with ``workspace``: that project's)."""
        return self._get("/permissions", workspace=workspace)

    def privacy_dataflow(self, workspace: str | None = None) -> dict[str, Any]:
        """``GET /privacy/dataflow`` — what leaves this computer (with ``workspace``: that project's settings)."""
        return self._get("/privacy/dataflow", workspace=workspace)

    def list_crash_reports(self) -> dict[str, Any]:
        """``GET /crash-reports`` — ``{items, enabled, directory}``."""
        return self._get("/crash-reports")

    def get_crash_report(self, report_id: str) -> dict[str, Any]:
        return self._get(f"/crash-reports/{_seg(report_id)}")

    def clear_crash_reports(self) -> dict[str, Any]:
        return self.request("DELETE", "/crash-reports")

    def set_provider_zero_data_retention(self, provider_id: str, attested: bool) -> dict[str, Any]:
        """``PUT /providers/{id}/zero_data_retention`` — "my account has a zero-data-retention agreement"."""
        return self.request(
            "PUT",
            f"/providers/{_seg(provider_id)}/zero_data_retention",
            json_body={"zero_data_retention": attested},
        )

    def set_provider_key(self, provider_id: str, api_key: str) -> dict[str, Any]:
        return self.request("PUT", f"/providers/{_seg(provider_id)}/key", json_body={"api_key": api_key})

    def test_provider(self, provider_id: str, model: str | None = None) -> dict[str, Any]:
        return self._post(
            f"/providers/{_seg(provider_id)}/test", _drop_none({"model": model}), timeout=70 if model else None
        )

    def edit_provider(self, provider_id: str, changes: dict[str, Any]) -> dict[str, Any]:
        return self.request("PATCH", f"/providers/{_seg(provider_id)}", json_body=changes)

    def provider_models(self, provider_id: str, refresh: bool = False) -> dict[str, Any]:
        return self._get(f"/providers/{_seg(provider_id)}/models", refresh=refresh)

    def provider_usage(self, provider_id: str, workspace: str | None = None) -> dict[str, Any]:
        return self._get(f"/providers/{_seg(provider_id)}/usage", workspace=workspace)

    def remove_provider(self, provider_id: str) -> None:
        self.request("DELETE", f"/providers/{_seg(provider_id)}")

    def list_apis(self) -> list[dict[str, Any]]:
        return unwrap_items(self._get("/apis"))

    def save_api(
        self,
        api_id: str,
        kind: str,
        *,
        api_key: str | None = None,
        mailto: str | None = None,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        body = _drop_none(
            {"id": api_id, "kind": kind, "api_key": api_key, "mailto": mailto, "base_url": base_url}
        )
        return self._post("/apis", body)

    def set_api_enabled(self, api_id: str, enabled: bool) -> dict[str, Any]:
        """Switch an API on or off: the ``[apis.<id>]`` entry; for a known API's kind without such an
        entry, the existing entries of that kind, else a new entry (the answer names the entry)."""
        return self._post("/apis", {"id": api_id, "enabled": enabled})

    def test_api(self, api_id: str) -> dict[str, Any]:
        return self._post(f"/apis/{_seg(api_id)}/test")

    # --- compute servers -----------------------------------------------------------------------
    def list_compute_backends(self, workspace: str | None = None) -> dict[str, Any]:
        """``GET /compute/backends`` → ``{items, kinds, default?}`` (``default`` with ``workspace``)."""
        body = self._get("/compute/backends", workspace=workspace)
        return body if isinstance(body, dict) else {"items": unwrap_items(body)}

    def save_compute_backend(self, backend_id: str, fields: dict[str, Any], *, replace: bool = True) -> dict[str, Any]:
        """``PUT /compute/backends/{id}`` (``replace=False`` → 409 ``compute.backend_exists``)."""
        body = {**_drop_none(fields), "replace": replace}
        return self.request("PUT", f"/compute/backends/{_seg(backend_id)}", json_body=body)

    def remove_compute_backend(self, backend_id: str) -> None:
        self.request("DELETE", f"/compute/backends/{_seg(backend_id)}")

    def test_compute_backend(self, backend_id: str) -> dict[str, Any]:
        """Connection check; problems come back as ``{ok: false, code, details}``, not as errors.
        Waits up to :data:`COMPUTE_TEST_TIMEOUT` (the server's worst case is below it)."""
        return self._post(f"/compute/backends/{_seg(backend_id)}/test", timeout=COMPUTE_TEST_TIMEOUT)

    def set_default_compute_backend(self, ws: str, backend_id: str) -> dict[str, Any]:
        return self.request("PUT", f"/workspaces/{_seg(ws)}/compute/default", json_body={"backend": backend_id})

    # --- optional components ---------------------------------------------------------------------
    def list_components(self) -> list[dict[str, Any]]:
        """``GET /components`` → every optional component with its state."""
        return unwrap_items(self._get("/components"))

    def get_component(self, component_id: str) -> dict[str, Any]:
        """``GET /components/{id}`` → state, progress, last error, log tail, install record."""
        return self._get(f"/components/{_seg(component_id)}")

    def install_component(self, component_id: str, *, accept_license: bool = False) -> dict[str, Any]:
        """``POST /components/{id}/install`` → 202 + the view; the download runs on the server."""
        return self._post(f"/components/{_seg(component_id)}/install", {"accept_license": accept_license})

    def cancel_component_install(self, component_id: str) -> dict[str, Any]:
        return self._post(f"/components/{_seg(component_id)}/cancel")

    def remove_component(self, component_id: str) -> None:
        self.request("DELETE", f"/components/{_seg(component_id)}")

    def check_component(self, component_id: str) -> dict[str, Any]:
        """``POST /components/{id}/check`` → ``{ok, component, details}``; loads the model, so it can take
        minutes (:data:`COMPONENT_CHECK_TIMEOUT`)."""
        return self._post(f"/components/{_seg(component_id)}/check", timeout=COMPONENT_CHECK_TIMEOUT)

    # --- experiments & runs ----------------------------------------------------------------------
    def list_experiments(self, ws: str) -> list[dict[str, Any]]:
        return unwrap_items(self._get(f"/workspaces/{_seg(ws)}/experiments"))

    def list_runs(
        self, ws: str, *, experiment: str | None = None, point: str | None = None, mark: str | None = None
    ) -> list[dict[str, Any]]:
        return unwrap_items(
            self._get(f"/workspaces/{_seg(ws)}/runs", experiment=experiment, point=point, mark=mark)
        )

    def get_run(self, ws: str, rid: str) -> dict[str, Any]:
        return self._get(f"/workspaces/{_seg(ws)}/runs/{_seg(rid)}")

    def import_run(
        self,
        ws: str,
        path: str | Path,
        *,
        experiment: str | None = None,
        title: str | None = None,
        point: str | None = None,
        backend: str | None = None,
        labels: dict[str, str] | None = None,
        mark: str | None = None,
        mark_reason: str | None = None,
        allow_duplicate: bool = False,
    ) -> dict[str, Any]:
        """``POST …/runs:import`` with an absolute local folder → ``{run, experiment, warnings, plan, …}``.

        No read timeout (:data:`IMPORT_TIMEOUT`): the server answers once everything is copied. A
        folder whose files were already imported is refused (409 ``run.already_imported`` naming the
        run) unless ``allow_duplicate``."""
        body = _drop_none(
            {
                "path": str(path),
                "experiment": experiment,
                "title": title,
                "point": point,
                "backend": backend,
                "labels": labels or None,
                "mark": mark,
                "mark_reason": mark_reason,
                "allow_duplicate": allow_duplicate or None,
            }
        )
        return self._post(f"/workspaces/{_seg(ws)}/runs:import", body, timeout=IMPORT_TIMEOUT)

    def export_pack(
        self,
        ws: str,
        points: list[str],
        *,
        venue: str | None = None,
        out: str | Path | None = None,
        zip_file: bool = False,
    ) -> dict[str, Any]:
        """``POST …/papers:pack {points, venue?, out?, zip?}`` → ``{name, path, zip, files, bytes,
        manifest, warnings, …}``. ``out`` must be an absolute path on this machine (default: the
        workspace's ``papers/packs/``)."""
        body = _drop_none(
            {"points": list(points), "venue": venue, "out": str(out) if out is not None else None, "zip": zip_file}
        )
        return self._post(f"/workspaces/{_seg(ws)}/papers:pack", body, timeout=IMPORT_TIMEOUT)

    # --- datasets (docs/dev/COMPUTE.md §11) ------------------------------------------------------
    def list_datasets(self, ws: str) -> dict[str, Any]:
        """``GET …/datasets`` → ``{items, manifest, runs_data_differs}``."""
        return self._get(f"/workspaces/{_seg(ws)}/datasets")

    def get_dataset(self, ws: str, did: str) -> dict[str, Any]:
        return self._get(f"/workspaces/{_seg(ws)}/datasets/{_seg(did)}")

    def import_dataset(self, ws: str, path: str | Path, fields: dict[str, Any]) -> dict[str, Any]:
        """``POST …/datasets:import {path, name, kind?, source?, license?, version?, description?,
        citation?}`` → ``{dataset, warnings}``. No read timeout: the answer comes once the data are copied."""
        body = _drop_none({"path": str(path), **fields})
        return self._post(f"/workspaces/{_seg(ws)}/datasets:import", body, timeout=IMPORT_TIMEOUT)

    def register_dataset(self, ws: str, path: str, fields: dict[str, Any]) -> dict[str, Any]:
        """``POST …/datasets {path (under data/raw or data/processed), name, …}`` → ``{dataset, warnings}``."""
        body = _drop_none({"path": path, **fields})
        return self._post(f"/workspaces/{_seg(ws)}/datasets", body, timeout=IMPORT_TIMEOUT)

    def update_dataset(self, ws: str, did: str, changes: dict[str, Any]) -> dict[str, Any]:
        return self.request("PATCH", f"/workspaces/{_seg(ws)}/datasets/{_seg(did)}", json_body=_drop_none(changes))

    def rehash_dataset(self, ws: str, did: str) -> dict[str, Any]:
        return self._post(f"/workspaces/{_seg(ws)}/datasets/{_seg(did)}/rehash", timeout=IMPORT_TIMEOUT)

    def remove_dataset(self, ws: str, did: str) -> None:
        self.request("DELETE", f"/workspaces/{_seg(ws)}/datasets/{_seg(did)}")

    def data_manifest(self, ws: str, *, refresh: bool = False) -> dict[str, Any]:
        """``GET`` (or, with ``refresh``, ``POST``) ``…/data/manifest`` → the manifest status."""
        if refresh:
            return self._post(f"/workspaces/{_seg(ws)}/data/manifest", timeout=IMPORT_TIMEOUT)
        return self._get(f"/workspaces/{_seg(ws)}/data/manifest")

    def check_data_files(self, ws: str) -> dict[str, Any]:
        """``POST …/data/manifest:check``: hash the files never checked on this computer → the manifest
        status. No read timeout (:data:`IMPORT_TIMEOUT`): it reads the files."""
        return self._post(f"/workspaces/{_seg(ws)}/data/manifest:check", timeout=IMPORT_TIMEOUT)

    # --- figures and tables from the ledger (docs/dev/WRITING.md §7) -----------------------------
    def list_figures(self, ws: str) -> list[dict[str, Any]]:
        return unwrap_items(self._get(f"/workspaces/{_seg(ws)}/figures"))

    def get_figure(self, ws: str, name: str) -> dict[str, Any]:
        return self._get(f"/workspaces/{_seg(ws)}/figures/{_seg(name)}")

    def register_figure(self, ws: str, name: str, body: dict[str, Any]) -> dict[str, Any]:
        """``POST …/figures/{name}/provenance {generator, script?, runs?, entries?, note?, overwrite?}``."""
        return self._post(f"/workspaces/{_seg(ws)}/figures/{_seg(name)}/provenance", _drop_none(body))

    def create_chart(self, ws: str, body: dict[str, Any]) -> dict[str, Any]:
        """``POST …/charts {name, kind?, metrics, runs?, split?, x?, title?, y_label?, width_mm?, overwrite?}``."""
        return self._post(f"/workspaces/{_seg(ws)}/charts", _drop_none(body))

    def redraw_chart(self, ws: str, name: str, *, width_mm: int | None = None) -> dict[str, Any]:
        return self._post(f"/workspaces/{_seg(ws)}/figures/{_seg(name)}/redraw", _drop_none({"width_mm": width_mm}))

    def list_tables(self, ws: str) -> list[dict[str, Any]]:
        return unwrap_items(self._get(f"/workspaces/{_seg(ws)}/tables"))

    def get_table(self, ws: str, name: str) -> dict[str, Any]:
        return self._get(f"/workspaces/{_seg(ws)}/tables/{_seg(name)}")

    def create_table(self, ws: str, body: dict[str, Any]) -> dict[str, Any]:
        """``POST …/tables {name, metrics, runs?, split?, paper?, overwrite?}``."""
        return self._post(f"/workspaces/{_seg(ws)}/tables", _drop_none(body))

    # --- reproduction packages (docs/dev/COMPUTE.md §12) -----------------------------------------
    def export_repro(
        self,
        ws: str,
        *,
        paper: str | None = None,
        runs: list[str] | None = None,
        out: str | Path | None = None,
        zip_file: bool = True,
        include_code: bool = True,
        include_plan: bool = True,
    ) -> dict[str, Any]:
        """``POST …/repro {paper?, runs?, out?, zip?, include_code?, include_plan?}`` → ``{name, path, zip,
        files, bytes, manifest, warnings, …}``. No read timeout (code snapshots can take a while)."""
        body = _drop_none(
            {"paper": paper, "runs": list(runs or []), "out": str(out) if out is not None else None,
             "zip": zip_file, "include_code": include_code, "include_plan": include_plan}
        )  # fmt: skip
        return self._post(f"/workspaces/{_seg(ws)}/repro", body, timeout=IMPORT_TIMEOUT)

    # --- paper projects (docs/dev/WRITING.md) ---------------------------------------------------
    def list_papers(self, ws: str, *, include_archived: bool = False) -> list[dict[str, Any]]:
        return unwrap_items(self._get(f"/workspaces/{_seg(ws)}/papers", all=include_archived or None))

    def create_paper(self, ws: str, fields: dict[str, Any]) -> dict[str, Any]:
        """``POST …/papers {title, type?, paper_language?, venue?, template?, points?, experiments?,
        runs?, authors?, keywords?, prefix?}`` → the new paper."""
        return self._post(f"/workspaces/{_seg(ws)}/papers", _drop_none(dict(fields)))

    def paper_templates(
        self, ws: str, *, venue: str | None = None, language: str | None = None
    ) -> list[dict[str, Any]]:
        """With ``venue``: its official templates for papers in ``language`` first (``official: true``)."""
        return unwrap_items(self._get(f"/workspaces/{_seg(ws)}/papers:templates", venue=venue, language=language))

    def add_paper_template(self, ws: str, body: dict[str, Any]) -> dict[str, Any]:
        """``POST …/papers:templates`` → ``{template, report}``; the server builds a sample with it."""
        return self._post(f"/workspaces/{_seg(ws)}/papers:templates", _drop_none(body), timeout=400.0)

    def paper_template(self, ws: str, tid: str) -> dict[str, Any]:
        return self._get(f"/workspaces/{_seg(ws)}/papers:templates/{_seg(tid)}")

    def try_paper_template(self, ws: str, tid: str) -> dict[str, Any]:
        return self._post(f"/workspaces/{_seg(ws)}/papers:templates/{_seg(tid)}/trial", timeout=400.0)

    def set_paper_template_venues(self, ws: str, tid: str, venues: list[str]) -> dict[str, Any]:
        return self.request("PATCH", f"/workspaces/{_seg(ws)}/papers:templates/{_seg(tid)}", json_body={"venues": venues})

    def remove_paper_template(self, ws: str, tid: str) -> dict[str, Any]:
        """→ ``{papers}``: those of the project that used it."""
        return self.request("DELETE", f"/workspaces/{_seg(ws)}/papers:templates/{_seg(tid)}")

    def get_paper(self, ws: str, pid: str) -> dict[str, Any]:
        return self._get(f"/workspaces/{_seg(ws)}/papers/{_seg(pid)}")

    def set_paper_format(self, ws: str, pid: str, changes: dict[str, Any]) -> dict[str, Any]:
        """``PUT …/papers/{pid}/format {venue?, template?, page_limit?, page_limit_counts?, short_title?, names?,
        toml_sha256?}`` → the paper (``null`` removes a setting, a missing key keeps it)."""
        return self.request("PUT", f"/workspaces/{_seg(ws)}/papers/{_seg(pid)}/format", json_body=dict(changes))

    def accept_format(self, ws: str, pid: str, *, gate: str, reason: str, revision: int | None = None) -> dict[str, Any]:
        """``POST …/papers/{pid}/format/accept``: an open gate about the author names, as of ``revision``."""
        body = _drop_none({"gate": gate, "reason": reason, "revision": revision})
        return self._post(f"/workspaces/{_seg(ws)}/papers/{_seg(pid)}/format/accept", body)

    def paper_values(self, ws: str, pid: str) -> dict[str, Any]:
        return self._post(f"/workspaces/{_seg(ws)}/papers/{_seg(pid)}/values")

    def lint_numbers(self, ws: str, pid: str) -> dict[str, Any]:
        return self._post(f"/workspaces/{_seg(ws)}/papers/{_seg(pid)}/lint-numbers")

    def cite_check(self, ws: str, pid: str, *, recheck_retractions: bool = True) -> dict[str, Any]:
        """Citation gate; first re-checks the retraction status of the cited entries (network, DOIs
        only) unless ``recheck_retractions`` is false."""
        body = {} if recheck_retractions else {"recheck_retractions": False}
        return self._post(f"/workspaces/{_seg(ws)}/papers/{_seg(pid)}/cite-check", body, timeout=300.0)

    def build_paper(self, ws: str, pid: str, *, engine: str = "auto", timeout_s: int = 180) -> dict[str, Any]:
        """Synchronous build; waits ``timeout_s`` plus a margin for preparing and reading the logs."""
        body = {"engine": engine, "timeout_s": timeout_s}
        return self._post(f"/workspaces/{_seg(ws)}/papers/{_seg(pid)}/build", body, timeout=float(timeout_s) + 120.0)

    def export_paper_word(
        self,
        ws: str,
        pid: str,
        *,
        csl: str | None = None,
        reference_doc: str | None = None,
        timeout_s: int = 120,
    ) -> dict[str, Any]:
        """Synchronous one-way Word export; waits ``timeout_s`` plus a preparation margin."""
        body = _drop_none({"csl": csl, "reference_doc": reference_doc, "timeout_s": timeout_s})
        return self._post(
            f"/workspaces/{_seg(ws)}/papers/{_seg(pid)}/word", body, timeout=float(timeout_s) + 120.0
        )

    def paper_gates(self, ws: str, pid: str) -> list[dict[str, Any]]:
        return unwrap_items(self._get(f"/workspaces/{_seg(ws)}/papers/{_seg(pid)}/gates"))

    def mark_paper(
        self, ws: str, pid: str, action: str, *, reason: str | None = None, revision: int | None = None
    ) -> dict[str, Any]:
        body = _drop_none({"action": action, "reason": reason, "revision": revision})
        return self._post(f"/workspaces/{_seg(ws)}/papers/{_seg(pid)}/mark", body)

    # --- the writing job (docs/dev/WRITING.md part 2) -----------------------------------------------
    def start_writing(
        self,
        ws: str,
        pid: str,
        *,
        sections: list[str] | None = None,
        engine: str = "auto",
        timeout_s: int = 180,
        budget: float | None = None,
        models: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """``POST …/papers/{pid}/write`` → the ``write`` job (202)."""
        body = _drop_none(
            {
                "sections": list(sections) if sections else None,
                "engine": engine,
                "timeout_s": timeout_s,
                "budget": budget,
                "models": models or None,
            }
        )
        return self._post(f"/workspaces/{_seg(ws)}/papers/{_seg(pid)}/write", body)

    def get_outline(self, ws: str, pid: str) -> dict[str, Any]:
        return self._get(f"/workspaces/{_seg(ws)}/papers/{_seg(pid)}/outline")

    def outline_action(self, ws: str, pid: str, action: str, *, note: str = "") -> dict[str, Any]:
        """``confirm`` the outline or ``revise`` it with ``note`` (answers the writing job's question)."""
        return self._post(f"/workspaces/{_seg(ws)}/papers/{_seg(pid)}/outline", {"action": action, "note": note})

    def list_reference_proposals(self, ws: str, pid: str, *, include_closed: bool = False) -> list[dict[str, Any]]:
        return unwrap_items(
            self._get(f"/workspaces/{_seg(ws)}/papers/{_seg(pid)}/references", all=include_closed or None)
        )

    def accept_reference(self, ws: str, pid: str, rid: str, *, candidate: int = 1) -> dict[str, Any]:
        return self._post(
            f"/workspaces/{_seg(ws)}/papers/{_seg(pid)}/references/{_seg(rid)}/accept", {"candidate": candidate}
        )

    def dismiss_reference(self, ws: str, pid: str, rid: str) -> dict[str, Any]:
        return self._post(f"/workspaces/{_seg(ws)}/papers/{_seg(pid)}/references/{_seg(rid)}/dismiss")

    # --- the reference library (docs/dev/REFERENCES.md) -----------------------------------------
    def list_references(self, ws: str, *, status: str | None = None) -> dict[str, Any]:
        """``{items, counts}``; ``status``: ``citable`` / ``unverified`` / ``retracted`` (``all``: every entry)."""
        return self._get(f"/workspaces/{_seg(ws)}/references", status=None if status in (None, "all") else status)

    def get_reference(self, ws: str, citekey: str) -> dict[str, Any]:
        return self._get(f"/workspaces/{_seg(ws)}/references/{_seg(citekey)}")

    def add_reference(self, ws: str, body: dict[str, Any]) -> dict[str, Any]:
        """Add a known work (verified first; ``allow_unverified`` keeps one that cannot be verified)."""
        return self._post(f"/workspaces/{_seg(ws)}/references", body, timeout=180.0)

    def references_from_points(
        self, ws: str, points: list[str], *, keys: list[str] | None = None
    ) -> list[dict[str, Any]]:
        body = _drop_none({"points": points, "keys": keys})
        return unwrap_items(self._post(f"/workspaces/{_seg(ws)}/references:from-points", body, timeout=600.0))

    def check_retractions(
        self, ws: str, *, citekeys: list[str] | None = None, paper: str | None = None, force: bool = False
    ) -> dict[str, Any]:
        body = _drop_none({"citekeys": citekeys, "paper": paper, "force": force or None})
        return self._post(f"/workspaces/{_seg(ws)}/references:check-retractions", body, timeout=600.0)

    def confirm_reference(self, ws: str, citekey: str, *, note: str, revision: int | None = None) -> dict[str, Any]:
        body = _drop_none({"note": note, "revision": revision})
        return self._post(f"/workspaces/{_seg(ws)}/references/{_seg(citekey)}/confirm", body)

    def remove_reference(self, ws: str, citekey: str, *, revision: int | None = None) -> None:
        self.request("DELETE", f"/workspaces/{_seg(ws)}/references/{_seg(citekey)}", params={"revision": revision})

    def fetch_fulltext(self, ws: str, citekey: str, *, prefer: str = "auto", refresh: bool = False) -> dict[str, Any]:
        """Download and parse the open-access full text (can take minutes for a large PDF)."""
        body = _drop_none({"prefer": prefer, "refresh": refresh or None})
        return self._post(f"/workspaces/{_seg(ws)}/references/{_seg(citekey)}/fulltext", body, timeout=900.0)

    def read_fulltext(self, ws: str, citekey: str) -> dict[str, Any]:
        return self._get(f"/workspaces/{_seg(ws)}/references/{_seg(citekey)}/fulltext")

    def preview_reference_import(self, ws: str, content_base64: str) -> dict[str, Any]:
        """``POST …/references:import-preview``: parse and preview an exported reference file."""
        return self._post(
            f"/workspaces/{_seg(ws)}/references:import-preview",
            {"content_base64": content_base64},
            timeout=120.0,
        )

    def import_references(
        self, ws: str, content_base64: str, *, sha256: str, entries: list[int] | None = None
    ) -> dict[str, Any]:
        """``POST …/references:import``: import chosen entries as unverified."""
        body = _drop_none({"content_base64": content_base64, "sha256": sha256, "entries": entries})
        return self._post(f"/workspaces/{_seg(ws)}/references:import", body, timeout=120.0)

    def verify_references(self, ws: str, citekeys: list[str]) -> dict[str, Any]:
        """``POST …/references:verify``: verify existing unverified entries against literature services."""
        return self._post(
            f"/workspaces/{_seg(ws)}/references:verify", {"citekeys": citekeys}, timeout=600.0
        )

    # --- the review stage (docs/dev/WRITING.md part 3) -------------------------------------------------
    def start_review(
        self,
        ws: str,
        pid: str,
        *,
        rounds: int | None = None,
        revise: bool = True,
        engine: str = "auto",
        timeout_s: int = 180,
        budget: float | None = None,
        models: dict[str, Any] | None = None,
        panel: bool | None = None,
    ) -> dict[str, Any]:
        """``POST …/papers/{pid}/review`` → the ``review`` job (202). ``panel``: the review panel for this
        job (``None``: paper.toml ``[review] panel``)."""
        body = _drop_none(
            {
                "rounds": rounds,
                "revise": revise,
                "engine": engine,
                "timeout_s": timeout_s,
                "budget": budget,
                "models": models or None,
                "panel": panel,
            }
        )
        return self._post(f"/workspaces/{_seg(ws)}/papers/{_seg(pid)}/review", body)

    def list_reviews(self, ws: str, pid: str) -> dict[str, Any]:
        """``{items: [round summary], last_review, review_waived}``."""
        return self._get(f"/workspaces/{_seg(ws)}/papers/{_seg(pid)}/reviews")

    def get_review(self, ws: str, pid: str, round_no: int | str = "latest") -> dict[str, Any]:
        return self._get(f"/workspaces/{_seg(ws)}/papers/{_seg(pid)}/reviews/{_seg(str(round_no))}")

    def accept_review(self, ws: str, pid: str, *, reason: str, items: list[str] | None = None) -> dict[str, Any]:
        body = _drop_none({"reason": reason, "items": list(items) if items else None})
        return self._post(f"/workspaces/{_seg(ws)}/papers/{_seg(pid)}/review/accept", body)

    def review_external(
        self, ws: str, path: str | Path, *, out: str | Path | None = None, confirm_remote: bool = False
    ) -> dict[str, Any]:
        """``POST …/papers:review-external`` (synchronous: two reviewer calls; no read timeout)."""
        body = _drop_none(
            {"path": str(path), "out": str(out) if out is not None else None, "confirm_remote": confirm_remote}
        )
        return self._post(f"/workspaces/{_seg(ws)}/papers:review-external", body, timeout=IMPORT_TIMEOUT)

    # --- citation support check (docs/dev/WRITING.md part 5) ----------------------------------------
    def get_cite_support(self, ws: str, pid: str, *, refresh: bool = False) -> dict[str, Any]:
        """``GET …/papers/{pid}/cite-support`` → ``{report, markdown, fresh, estimate}``."""
        return self._get(
            f"/workspaces/{_seg(ws)}/papers/{_seg(pid)}/cite-support", refresh=refresh or None
        )

    def start_cite_support(
        self,
        ws: str,
        pid: str,
        *,
        budget: float | None = None,
        models: dict[str, Any] | None = None,
        refresh: bool = False,
    ) -> dict[str, Any]:
        """``POST …/papers/{pid}/cite-support`` → the ``cite_support`` job (202)."""
        body = _drop_none({"budget": budget, "models": models or None, "refresh": refresh})
        return self._post(f"/workspaces/{_seg(ws)}/papers/{_seg(pid)}/cite-support", body)

    def mark_run(
        self, ws: str, rid: str, mark: str, *, reason: str | None = None, revision: int | None = None
    ) -> dict[str, Any]:
        body = _drop_none({"mark": mark, "reason": reason, "revision": revision})
        return self._post(f"/workspaces/{_seg(ws)}/runs/{_seg(rid)}/mark", body)

    # --- knowledge & skills --------------------------------------------------------------------
    def list_kb(self, workspace: str | None = None) -> list[dict[str, Any]]:
        return unwrap_items(self._get("/kb", workspace=workspace))

    def add_kb(
        self,
        path: str | Path,
        scope: str = "project",
        *,
        workspace: str | None = None,
        subdir: str | None = None,
        overwrite: bool = False,
        replace: bool = False,
    ) -> dict[str, Any]:
        """``POST /kb``: a knowledge pack (a folder with ``kbpack.toml``) or Markdown / text / PDF files
        and folders (the server decides, ``kind="auto"``); indexed in the background."""
        body = _drop_none({"path": str(path), "scope": scope, "workspace": workspace, "subdir": subdir})
        if overwrite:
            body["overwrite"] = True
        if replace:
            body["replace"] = True
        return self._post("/kb", body)

    def kb_status(self, workspace: str | None = None, *, locale: str | None = None) -> dict[str, Any]:
        """``GET /kb/status``: index health per layer, the embedder / reranker, the last refresh."""
        return self._get("/kb/status", workspace=workspace, locale=locale)

    def kb_refresh(
        self,
        workspace: str | None = None,
        *,
        rebuild: bool = False,
        wait: bool = False,
        locale: str | None = None,
    ) -> dict[str, Any]:
        """``POST /kb/refresh``: ``{"started": true}`` (in the background), or the report with ``wait``."""
        body = _drop_none({"workspace": workspace, "rebuild": rebuild, "wait": wait, "locale": locale})
        return self._post("/kb/refresh", body, timeout=IMPORT_TIMEOUT if wait else None)

    def list_skills(self, workspace: str | None = None) -> list[dict[str, Any]]:
        return unwrap_items(self._get("/skills", workspace=workspace))

    def add_skill(
        self, path: str | Path, scope: str = "project", *, workspace: str | None = None
    ) -> dict[str, Any]:
        return self._post("/skills", _drop_none({"path": str(path), "scope": scope, "workspace": workspace}))

    def list_skill_overrides(self, workspace: str | None = None) -> list[dict[str, Any]]:
        """``GET /skills/overrides``: the builtin copies whose builtin changed or was removed."""
        return unwrap_items(self._get("/skills/overrides", workspace=workspace))

    def override_skill(
        self, name: str, scope: str = "project", *, workspace: str | None = None, overwrite: bool = False
    ) -> dict[str, Any]:
        """``POST /skills/{name}/override``: copy a builtin into a writable layer."""
        body = _drop_none({"scope": scope, "workspace": workspace, "overwrite": overwrite})
        return self._post(f"/skills/{_seg(name)}/override", body)

    def skill_diff(
        self, name: str, scope: str | None = None, *, workspace: str | None = None
    ) -> dict[str, Any]:
        """``GET /skills/{name}/diff``: copy→builtin and builtin-as-copied→builtin diffs."""
        return self._get(f"/skills/{_seg(name)}/diff", scope=scope, workspace=workspace)

    def keep_skill(
        self, name: str, scope: str | None = None, *, workspace: str | None = None
    ) -> dict[str, Any]:
        """``POST /skills/{name}/keep``: keep my copy (re-point its source at the builtin now)."""
        return self._post(f"/skills/{_seg(name)}/keep", _drop_none({"scope": scope, "workspace": workspace}))

    def skill_scripts(
        self, name: str, scope: str | None = None, *, workspace: str | None = None
    ) -> dict[str, Any]:
        """``GET /skills/{name}/scripts``: the script files, strict hash and consent status."""
        return self._get(f"/skills/{_seg(name)}/scripts", scope=scope, workspace=workspace)

    def confirm_skill_scripts(
        self,
        name: str,
        scope: str | None = None,
        *,
        workspace: str | None = None,
        expected_sha256: str | None = None,
    ) -> dict[str, Any]:
        """``POST /skills/{name}/confirm``: record script consent (bound to ``expected_sha256``)."""
        body = _drop_none({"scope": scope, "workspace": workspace, "expected_sha256": expected_sha256})
        return self._post(f"/skills/{_seg(name)}/confirm", body)

    def revoke_skill_scripts(
        self, name: str, scope: str | None = None, *, workspace: str | None = None
    ) -> dict[str, Any]:
        """``DELETE /skills/{name}/confirm``: withdraw the script consent (``{revoked}``)."""
        return self.request(
            "DELETE", f"/skills/{_seg(name)}/confirm", params={"scope": scope, "workspace": workspace}
        )

    # --- chat conversations (the shared sessions; orange chat …) -------------------------------
    def list_conversations(self, ws: str, *, limit: int = 50) -> list[dict[str, Any]]:
        """``GET /workspaces/{ws}/conversations``: the conversations, newest first."""
        return unwrap_items(self._get(f"/workspaces/{_seg(ws)}/conversations", limit=limit))

    def get_conversation(self, ws: str, conversation_id: str) -> dict[str, Any]:
        """``GET /workspaces/{ws}/conversations/{cid}``: messages, pending questions and approvals."""
        return self._get(f"/workspaces/{_seg(ws)}/conversations/{_seg(conversation_id)}")

    def rename_conversation(self, ws: str, conversation_id: str, title: str) -> dict[str, Any]:
        """``PATCH /workspaces/{ws}/conversations/{cid}``: set the title."""
        return self.request(
            "PATCH",
            f"/workspaces/{_seg(ws)}/conversations/{_seg(conversation_id)}",
            json_body={"title": title},
        )

    def delete_conversation(self, ws: str, conversation_id: str) -> None:
        """``DELETE /workspaces/{ws}/conversations/{cid}``: delete it and its attached files."""
        self.request("DELETE", f"/workspaces/{_seg(ws)}/conversations/{_seg(conversation_id)}")

    # --- events (SSE) --------------------------------------------------------------------------
    @contextmanager
    def _stream(
        self, path: str, *, headers: dict[str, str], params: dict[str, Any] | None
    ) -> Iterator[httpx.Response]:
        url = "/api" + path
        timeout = httpx.Timeout(60.0, connect=5.0)  # pings arrive every 15 s
        kwargs: dict[str, Any] = {"headers": headers, "params": _clean_params(params), "timeout": timeout}
        with ExitStack() as stack:
            try:
                resp = stack.enter_context(self.http.stream("GET", url, **kwargs))
            except (httpx.ConnectError, OSError) as exc:
                if not self._fallback_to_tcp(exc):
                    raise
                resp = stack.enter_context(self.http.stream("GET", url, **kwargs))
            yield resp

    def stream_events(
        self,
        ws: str,
        *,
        since: int | None = None,
        reconnect: bool = True,
        max_retries: int = 5,
    ) -> Iterator[dict[str, Any]]:
        """Yield domain events (dicts with ``seq``, ``type``, ``subject``, ``data``) from the SSE stream.

        Resumes after a disconnect with ``Last-Event-ID`` (and ``?since=``) set to the last seen
        ``seq``; events at or below it are dropped. A stream the server closes cleanly is reopened
        after a short pause (like ``tail -f``); connection failures are retried with back-off and
        give up with :class:`ServerUnavailable` after ``max_retries`` consecutive failures. Before
        every reconnect ``server.json`` is re-read (a restarted server has a new token / port), and
        a ``401`` is retried once with the fresh descriptor. Close the generator to close the stream.
        """
        last = since
        failures = 0
        auth_retried = False
        path = f"/workspaces/{_seg(ws)}/events"
        while True:
            headers = {"Accept": "text/event-stream", "Cache-Control": "no-cache"}
            params: dict[str, Any] = {}
            if last is not None:
                headers["Last-Event-ID"] = str(last)
                params["since"] = last
            try:
                with self._stream(path, headers=headers, params=params) as resp:
                    if resp.status_code >= 400:
                        resp.read()
                        raise error_from_response(resp)
                    failures = 0
                    auth_retried = False
                    for msg in parse_sse(resp.iter_lines()):
                        event = msg.json()
                        if not isinstance(event, dict):
                            continue
                        seq = event.get("seq")
                        if not isinstance(seq, int):
                            try:
                                seq = int(msg.id) if msg.id is not None else None
                            except ValueError:
                                seq = None
                        if seq is not None:
                            if last is not None and seq <= last:
                                continue
                            last = seq
                            event.setdefault("seq", seq)
                        if not event.get("type"):
                            event["type"] = msg.event
                        yield event
            except OrangeApiError as exc:
                if exc.status == 401 and not auth_retried and self.refresh_server_info():
                    auth_retried = True  # the server restarted with a new token: retry once
                    continue
                raise
            except (httpx.TransportError, OSError) as exc:
                failures += 1
                if not reconnect or failures > max_retries:
                    if isinstance(exc, httpx.TransportError):
                        raise self._unavailable(exc) from exc
                    raise ServerUnavailable(message=str(exc)) from exc
                log.debug("event stream interrupted (%s); resuming after seq %s", exc, last)
                _sleep(min(10.0, 0.5 * 2 ** (failures - 1)))
                self.refresh_server_info()
                continue
            # The server closed the stream cleanly: reopen it (resuming after ``last``).
            if not reconnect:
                return
            _sleep(1.0)
            self.refresh_server_info()


# ============================================================================================
# server lifecycle
# ============================================================================================


def probe_server(home: Path | None = None, *, timeout: float = 5.0) -> OrangeClient | None:
    """A client for the live server described by ``server.json``, or ``None`` if there is none.

    Raises :class:`ServerIncompatible` when a live server speaks another API version.
    """
    home = Path(home) if home is not None else orange_home(create=False)
    info = read_server_info(home)
    if info is None or (info.pid is not None and not pid_alive(info.pid)):
        return None
    if info.port is None and not HomePaths(home).server_sock.exists() and not info.socket:
        return None
    client = OrangeClient(home, info=info, timeout=timeout)
    try:
        version = client.version()
    except ServerUnavailable:
        client.close()
        return None
    except OrangeApiError as exc:
        log.debug("server at %s did not answer /api/version: %s", client.tcp_base_url, exc)
        client.close()
        return None
    if not isinstance(version, dict):
        client.close()
        return None
    try:
        check_compatible(version)
    except ServerIncompatible:
        client.close()
        raise
    client.close()
    live = OrangeClient(home, info=info)
    live.server_version = version
    return live


def server_log_path(home: Path) -> Path:
    """Where the start-up output of a spawned server goes (diagnostics when it fails to start)."""
    return HomePaths(home).cache / "server-start.log"


def spawn_server(home: Path) -> subprocess.Popen[bytes]:
    """Start ``<python> -m orange_server --detach`` in its own session; returns the launcher process."""
    paths = HomePaths(home)
    paths.ensure(paths.cache)
    log_path = server_log_path(home)
    env = dict(os.environ)
    env["ORANGE_HOME"] = str(home)
    kwargs: dict[str, Any] = {"stdin": subprocess.DEVNULL, "env": env, "close_fds": True}
    if os.name == "posix":
        kwargs["start_new_session"] = True
    else:  # pragma: no cover - Windows
        kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
    with open(log_path, "ab") as out:
        return subprocess.Popen(
            [sys.executable, "-m", SERVER_MODULE, "--detach"], stdout=out, stderr=subprocess.STDOUT, **kwargs
        )


def server_lock_held(home: Path) -> bool:
    """True while some process holds ``<home>/server.lock`` (a server is running or starting)."""
    path = Path(home) / SERVER_LOCK_NAME
    if not path.exists():
        return False
    probe = filelock.FileLock(str(path), timeout=0)
    try:
        probe.acquire()
    except filelock.Timeout:
        return True
    except OSError:  # pragma: no cover - unreadable lock file: let the HTTP probe decide
        return False
    probe.release()
    return False


def _other_server_starting(home: Path) -> bool:
    """After our launcher failed: is another server (that won the start race) on its way up?"""
    if server_lock_held(home):
        return True
    info = read_server_info(home)
    return info is not None and pid_alive(info.pid)


@contextmanager
def _spawn_lock(home: Path, timeout: float) -> Iterator[bool]:
    """Serialize spawning among concurrent CLIs; yields False when the lock was not free in time."""
    paths = HomePaths(home)
    paths.ensure(paths.cache)
    lock = filelock.FileLock(str(paths.cache / SPAWN_LOCK_NAME), timeout=timeout)
    try:
        lock.acquire()
    except filelock.Timeout:
        yield False
        return
    try:
        yield True
    finally:
        lock.release()


def ensure_server(
    home: Path | None = None,
    *,
    timeout: float = DEFAULT_START_TIMEOUT,
    spawn: bool = True,
    on_spawn: Callable[[], None] | None = None,
) -> OrangeClient:
    """Return a client for a live, compatible server, starting one if needed.

    * live + compatible → client;
    * live but another API version → :class:`ServerIncompatible` (never starts a second server);
    * nothing running (no ``server.json``, dead pid, connection refused, ``/api/version`` failing) →
      take ``<home>/cache/spawn.lock`` (another CLI spawning at the same time makes us wait, then we
      use its server), spawn ``<sys.executable> -m orange_server --detach`` and poll for up to
      ``timeout`` seconds. A launcher exiting with a non-zero status fails fast
      (``cli.server_start_failed``) unless another server holds ``server.lock`` / a live
      ``server.json`` (it won the start race and is still booting: keep polling); a timeout raises
      ``cli.server_start_timeout``.
    """
    home = Path(home) if home is not None else orange_home()
    client = probe_server(home)
    if client is not None:
        return client
    if not spawn:
        raise ServerUnavailable(message="the Orange server is not running", details={"home": str(home)})
    log_path = str(server_log_path(home))
    with _spawn_lock(home, timeout + 5.0) as locked:
        client = probe_server(home)  # another CLI may have started it while we waited for the lock
        if client is not None:
            return client
        if locked:
            if on_spawn is not None:
                on_spawn()
            proc = spawn_server(home)
            deadline = _monotonic() + timeout
            while True:
                code = proc.poll()
                client = probe_server(home)
                if client is not None:
                    return client  # (also when our launcher lost a start race against another one)
                if code not in (None, 0) and not _other_server_starting(home):
                    raise ServerUnavailable(
                        "cli.server_start_failed",
                        f"the server exited with status {code}",
                        {"exit_code": code, "log": log_path},
                    )
                if _monotonic() >= deadline:
                    break
                _sleep(0.2)
    raise ServerUnavailable(
        "cli.server_start_timeout",
        f"the server did not start within {timeout:g} s",
        {"timeout": timeout, "log": log_path},
    )


def stop_server(home: Path | None = None, *, timeout: float = 10.0, force: bool = False) -> str:
    """Stop the server of ``server.json`` with SIGTERM.

    Returns ``not_running``, ``stopped``, ``timeout`` (still alive after ``timeout`` s) or
    ``unresponsive`` (the pid is alive but no Orange server answers there; nothing was signalled
    unless ``force``).
    """
    home = Path(home) if home is not None else orange_home(create=False)
    info = read_server_info(home)
    if info is None or info.pid is None or not pid_alive(info.pid):
        return "not_running"
    if not force:
        try:
            probed = probe_server(home)
        except ServerIncompatible:
            probed = OrangeClient(home, info=info)  # an Orange server of another version: still ours
        if probed is None:
            return "unresponsive"
        probed.close()
    try:
        os.kill(info.pid, signal.SIGTERM)
    except ProcessLookupError:
        return "stopped"
    deadline = _monotonic() + timeout
    while _still_running(home, info.pid):
        if _monotonic() >= deadline:
            return "timeout"
        _sleep(0.1)
    return "stopped"


def _still_running(home: Path, pid: int) -> bool:
    if os.name != "nt":
        return pid_alive(pid)
    try:  # pragma: no cover - Windows: no cheap pid probe, ask the server instead
        client = probe_server(home, timeout=1.0)
    except ServerIncompatible:
        return True
    if client is None:
        return False
    client.close()
    return True
