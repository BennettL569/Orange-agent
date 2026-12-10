"""Egress guard for tests (plan §5.18 "CI 里有一项出网断言测试：只允许访问你配置过的模型 Provider 和文献 API").

:class:`EgressGuard` patches Python's socket layer for as long as it is installed:

* ``socket.socket.connect`` / ``connect_ex`` / ``sendto`` (every TCP and UDP client, including
  ``ssl`` sockets, asyncio's ``sock_connect`` and therefore httpx / anyio),
* ``socket.create_connection`` (``http.client``, ``urllib``, ``smtplib`` …),
* ``socket.getaddrinfo`` / ``gethostbyname`` / ``gethostbyname_ex`` (DNS lookups; asyncio's
  ``loop.getaddrinfo`` calls ``socket.getaddrinfo`` at call time, so asyncio is covered too).

Unix sockets and loopback destinations (``127.0.0.0/8``, ``::1``, ``localhost``, the unspecified
address used for binding) pass. Every other destination is **recorded** — ``(host, port, kind,
stack)``, ``stack`` being the module names of the innermost frames — and **refused** with
:class:`EgressBlocked` (an ``OSError``, so clients fail as they would offline). Nothing ever leaves the
machine while the guard is on; :meth:`EgressGuard.violations` lists the attempts whose host is not in an
allow-list (:func:`orange_core.privacy.dataflow.egress_allowlist`).

Limits: only Python sockets are seen. Native code that opens sockets itself (LanceDB's Rust core,
a subprocess such as ``uv`` or ``docker``) is not; those are covered by
``packages/orange-core/tests/kb/test_telemetry.py`` and the components' OS sandbox (docs/dev/PRIVACY.md).

The pytest fixture ``egress_guard`` (registered in the repository's root ``conftest.py``) installs a
guard for one test. The CI egress assertion (``packages/orange-server/tests/privacy/test_egress.py``)
installs one in a fresh interpreter before anything else is imported.
"""

from __future__ import annotations

import ipaddress
import socket
import sys
import threading
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

__all__ = ["EgressAttempt", "EgressBlocked", "EgressGuard", "egress_guard", "is_local_host"]

_STACK_DEPTH = 12
_LOCAL_NAMES = frozenset({"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"})


class EgressBlocked(OSError):
    """A connection or DNS lookup to a non-local host while an :class:`EgressGuard` is installed."""


@dataclass(frozen=True)
class EgressAttempt:
    host: str
    port: int | None
    kind: str
    """``connect`` / ``connect_ex`` / ``sendto`` / ``create_connection`` / ``dns``."""
    stack: tuple[str, ...] = ()
    """Module names of the innermost frames (outside this module), innermost first."""

    def to_json(self) -> dict[str, Any]:
        return {"host": self.host, "port": self.port, "kind": self.kind, "stack": list(self.stack)}


def is_local_host(host: Any) -> bool:
    """``None`` / empty (bind to any), ``localhost`` names, loopback or unspecified IP addresses."""
    if host is None:
        return True
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    name = str(host).strip().lower().rstrip(".")
    if name in ("", "<broadcast>") or name in _LOCAL_NAMES or name.endswith(".localhost"):
        return name != "<broadcast>"
    try:
        addr = ipaddress.ip_address(name.strip("[]").split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        addr = addr.ipv4_mapped
    return addr.is_loopback or addr.is_unspecified


def _stack() -> tuple[str, ...]:
    names: list[str] = []
    frame = sys._getframe(2)
    while frame is not None and len(names) < _STACK_DEPTH:
        name = frame.f_globals.get("__name__")
        if isinstance(name, str) and name != __name__:
            names.append(name)
        frame = frame.f_back  # type: ignore[assignment]
    return tuple(names)


@dataclass
class EgressGuard:
    """Install with ``with EgressGuard() as guard:`` (or :meth:`install` / :meth:`uninstall`)."""

    attempts: list[EgressAttempt] = field(default_factory=list)
    _saved: dict[str, Any] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    # --- recording ------------------------------------------------------------------------------
    def _refuse(self, host: Any, port: Any, kind: str) -> EgressBlocked:
        host_s = host.decode("ascii", "replace") if isinstance(host, bytes) else str(host)
        try:
            port_i: int | None = int(port) if port is not None else None
        except (TypeError, ValueError):
            port_i = None
        attempt = EgressAttempt(host=host_s.lower(), port=port_i, kind=kind, stack=_stack())
        with self._lock:
            self.attempts.append(attempt)
        return EgressBlocked(f"egress to {host_s}:{port} blocked by the test egress guard")

    def _check_address(self, sock: Any, address: Any, kind: str) -> None:
        family = getattr(sock, "family", None)
        if family is not None and family not in (socket.AF_INET, socket.AF_INET6):
            return  # AF_UNIX and friends
        if isinstance(address, tuple) and address:
            host, port = address[0], (address[1] if len(address) > 1 else None)
        else:
            host, port = address, None
        if not is_local_host(host):
            raise self._refuse(host, port, kind)

    # --- install ----------------------------------------------------------------------------------
    def install(self) -> EgressGuard:
        if self._saved:
            return self
        guard = self
        sock_cls = socket.socket
        orig_connect = sock_cls.connect
        orig_connect_ex = sock_cls.connect_ex
        orig_sendto = sock_cls.sendto
        orig_create_connection = socket.create_connection
        orig_getaddrinfo = socket.getaddrinfo
        orig_gethostbyname = socket.gethostbyname
        orig_gethostbyname_ex = socket.gethostbyname_ex
        self._saved = {
            "connect": orig_connect,
            "connect_ex": orig_connect_ex,
            "sendto": orig_sendto,
            "create_connection": orig_create_connection,
            "getaddrinfo": orig_getaddrinfo,
            "gethostbyname": orig_gethostbyname,
            "gethostbyname_ex": orig_gethostbyname_ex,
        }

        def connect(self: socket.socket, address: Any) -> None:
            guard._check_address(self, address, "connect")
            return orig_connect(self, address)

        def connect_ex(self: socket.socket, address: Any) -> int:
            guard._check_address(self, address, "connect_ex")
            return orig_connect_ex(self, address)

        def sendto(self: socket.socket, data: Any, *args: Any) -> int:
            address = args[-1] if args else None
            guard._check_address(self, address, "sendto")
            return orig_sendto(self, data, *args)

        def create_connection(address: Any, *args: Any, **kwargs: Any) -> socket.socket:
            host, port = address[0], address[1]
            if not is_local_host(host):
                raise guard._refuse(host, port, "create_connection")
            return orig_create_connection(address, *args, **kwargs)

        def getaddrinfo(host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:
            if not is_local_host(host):
                raise guard._refuse(host, port, "dns")
            return orig_getaddrinfo(host, port, *args, **kwargs)

        def gethostbyname(host: str) -> str:
            if not is_local_host(host):
                raise guard._refuse(host, None, "dns")
            return orig_gethostbyname(host)

        def gethostbyname_ex(host: str) -> Any:
            if not is_local_host(host):
                raise guard._refuse(host, None, "dns")
            return orig_gethostbyname_ex(host)

        sock_cls.connect = connect  # type: ignore[method-assign]
        sock_cls.connect_ex = connect_ex  # type: ignore[method-assign]
        sock_cls.sendto = sendto  # type: ignore[method-assign,assignment]
        socket.create_connection = create_connection  # type: ignore[assignment]
        socket.getaddrinfo = getaddrinfo  # type: ignore[assignment]
        socket.gethostbyname = gethostbyname
        socket.gethostbyname_ex = gethostbyname_ex
        return self

    def uninstall(self) -> None:
        if not self._saved:
            return
        sock_cls = socket.socket
        sock_cls.connect = self._saved["connect"]  # type: ignore[method-assign]
        sock_cls.connect_ex = self._saved["connect_ex"]  # type: ignore[method-assign]
        sock_cls.sendto = self._saved["sendto"]  # type: ignore[method-assign]
        socket.create_connection = self._saved["create_connection"]
        socket.getaddrinfo = self._saved["getaddrinfo"]
        socket.gethostbyname = self._saved["gethostbyname"]
        socket.gethostbyname_ex = self._saved["gethostbyname_ex"]
        self._saved = {}

    def __enter__(self) -> EgressGuard:
        return self.install()

    def __exit__(self, *exc: Any) -> None:
        self.uninstall()

    # --- results ------------------------------------------------------------------------------------
    def hosts(self) -> set[str]:
        with self._lock:
            return {a.host for a in self.attempts}

    def violations(self, allowlist: Iterable[str]) -> list[EgressAttempt]:
        """Attempts whose host is not in ``allowlist`` (case-insensitive host names)."""
        allowed = {h.lower() for h in allowlist}
        with self._lock:
            return [a for a in self.attempts if a.host not in allowed]


try:  # the pytest fixture (this module is a pytest plugin of the root conftest.py)
    import pytest

    @pytest.fixture
    def egress_guard() -> Iterator[EgressGuard]:
        """An :class:`EgressGuard` installed for the duration of the test."""
        with EgressGuard() as guard:
            yield guard

except ImportError:  # pragma: no cover - pytest is a dev dependency only
    pass
