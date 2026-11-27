"""Security baseline of the local server (plan §5.17, ARCHITECTURE.md §9), as pure ASGI middleware.

Pure ASGI (not ``BaseHTTPMiddleware``) so SSE responses stream unbuffered. For every HTTP request,
in this order:

1. **Host allow-list** (DNS-rebinding defence): ``127.0.0.1:<port>``, ``localhost:<port>``,
   ``[::1]:<port>`` (+ ``extra_allowed_hosts``). Requests over the unix socket carry
   ``Host: orange``, which is accepted only when the ASGI scope has no TCP client. With
   ``--insecure-remote`` IP-literal hosts on the right port are accepted too (a rebinding attack
   needs a DNS name).
2. **Origin**: when present it must be the server's own origin (``http://<allowed host>:<port>``);
   ``Origin: null`` is refused. For ``/api`` requests a browser's ``Sec-Fetch-Site: cross-site`` /
   ``same-site`` is refused as well (another port on localhost is *same-site*).
3. **CSRF header**: ``POST/PUT/PATCH/DELETE`` need ``X-Orange-Client`` (``cli`` / ``web`` …); a
   custom header forces a CORS preflight, which this server never grants.
4. **Authentication** for ``/api/*`` except ``GET /api/version`` and ``POST /api/auth/session``:
   ``Authorization: Bearer <token>`` or the ``orange_session`` cookie (parsed as tolerantly as
   browsers do: other cookies of ``localhost`` — any port — must not hide it). Static assets are
   public.
5. **Body size**: a request body over ``max_body_bytes`` gets ``413 request_too_large`` (from its
   ``Content-Length`` before anything is read, or while a chunked body is read).

Every response gets ``nosniff``, ``Referrer-Policy: no-referrer``, ``X-Frame-Options: DENY`` and
``Cross-Origin-Resource-Policy: same-origin``; API responses ``Cache-Control: no-store``; HTML a
strict Content-Security-Policy. The authenticated principal and the client kind are stored in
``scope["state"]`` (``request.state.orange_principal`` / ``request.state.orange_client``).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from starlette.exceptions import HTTPException
from starlette.requests import cookie_parser
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from orange_server.auth import COOKIE_NAME, Principal
from orange_server.errors import (
    AuthRequired,
    ClientHeaderMissing,
    HostNotAllowed,
    OriginNotAllowed,
    error_response,
)
from orange_server.settings import LOOPBACK_NAMES, is_ip_literal

if TYPE_CHECKING:
    from orange_core.errors import OrangeError

    from orange_server.state import AppState

__all__ = [
    "CLIENT_HEADER",
    "MUTATING_METHODS",
    "PUBLIC_API",
    "SOCKET_HOST",
    "BodyTooLarge",
    "SecurityMiddleware",
    "allowed_origins",
    "host_allowed",
]

CLIENT_HEADER = "x-orange-client"
SOCKET_HOST = "orange"
MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
#: ``(method, path)`` pairs reachable without credentials.
PUBLIC_API = frozenset({("GET", "/api/version"), ("HEAD", "/api/version"), ("POST", "/api/auth/session")})
_CLIENT_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")

CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
    "font-src 'self' data:; connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; "
    "frame-ancestors 'none'"
)


def _split_host(value: str) -> tuple[str, int | None] | None:
    """``"127.0.0.1:8765"`` → ``("127.0.0.1", 8765)``; ``"[::1]:80"`` → ``("::1", 80)``; ``None`` if malformed."""
    value = value.strip()
    if not value or any(c in value for c in " /\\@?#"):
        return None
    if value.startswith("["):
        end = value.find("]")
        if end < 0:
            return None
        host, rest = value[1:end], value[end + 1 :]
        if rest and not rest.startswith(":"):
            return None
        port_text = rest[1:] if rest else ""
    else:
        if value.count(":") > 1:  # bare IPv6 without brackets is not a valid Host header
            return None
        host, _, port_text = value.partition(":")
    if port_text:
        if not port_text.isdigit() or len(port_text) > 5:
            return None
        port: int | None = int(port_text)
    else:
        port = None
    return host.lower().rstrip("."), port


def host_allowed(
    host: str,
    port: int | None,
    *,
    server_port: int,
    via_socket: bool,
    extra_hosts: tuple[str, ...] = (),
    insecure_remote: bool = False,
    bind_host: str | None = None,
) -> bool:
    """The Host rule (see module docstring). ``server_port == 0`` (not bound yet) accepts any port."""
    if via_socket and host == SOCKET_HOST and port is None:
        return True
    if host == SOCKET_HOST:
        return False
    names = set(LOOPBACK_NAMES) | {h.lower() for h in extra_hosts}
    if bind_host and not is_ip_literal(bind_host) and bind_host not in ("0.0.0.0", "::"):
        names.add(bind_host.lower())
    port_ok = server_port == 0 or port == server_port
    if host in names:
        return port_ok
    if insecure_remote and is_ip_literal(host):
        return port_ok
    return False


def allowed_origins(server_port: int, extra_hosts: tuple[str, ...] = ()) -> list[str]:
    """Origins the web UI can have (for documentation and the CLI ``orange web`` URL)."""
    out = []
    for name in ("127.0.0.1", "localhost", "[::1]", *extra_hosts):
        out.append(f"http://{name}:{server_port}")
    return out


def _headers(scope: Scope) -> dict[str, str]:
    """Lower-cased header map; repeated headers are joined with ``,`` (Host / Origin must not repeat),
    repeated ``Cookie`` headers with ``; `` (their own separator)."""
    out: dict[str, str] = {}
    for raw_key, raw_value in scope.get("headers") or []:
        key = raw_key.decode("latin-1").lower()
        value = raw_value.decode("latin-1")
        if key in out:
            value = f"{out[key]}{'; ' if key == 'cookie' else ','}{value}"
        out[key] = value
    return out


def _cookie(headers: dict[str, str], name: str) -> str | None:
    """Value of cookie ``name``. Starlette's tolerant parser (the one behind ``request.cookies``):
    ``http.cookies.SimpleCookie`` silently stops at the first cookie it dislikes (a space, quotes,
    JSON, a nameless cookie, a reserved name such as ``path``), and other apps on ``localhost`` can
    set such cookies for this host."""
    raw = headers.get("cookie")
    if not raw:
        return None
    return cookie_parser(raw).get(name) or None


class BodyTooLarge(HTTPException):
    """Raised while reading a request body over the limit (FastAPI re-raises ``HTTPException`` from
    body parsing; the error handler answers ``413 request_too_large``)."""

    def __init__(self, limit: int) -> None:
        super().__init__(status_code=413, detail=f"the request body is larger than {limit} bytes")


def _content_length(headers: dict[str, str]) -> int | None:
    raw = headers.get("content-length")
    if raw is None:
        return None
    raw = raw.strip()
    return int(raw) if raw.isdigit() else None


def _bearer(headers: dict[str, str]) -> str | None:
    value = headers.get("authorization", "")
    scheme, _, token = value.partition(" ")
    if scheme.lower() != "bearer":
        return None
    token = token.strip()
    return token or None


class SecurityMiddleware:
    """See the module docstring. ``app_state`` supplies the bound port, settings and credentials."""

    def __init__(
        self,
        app: ASGIApp,
        app_state: AppState | Callable[[], AppState],
        max_body_bytes: int | None = None,
    ) -> None:
        self.app = app
        self._state_ref = app_state
        self.max_body_bytes = max_body_bytes

    @property
    def state(self) -> AppState:
        ref = self._state_ref
        return ref() if callable(ref) else ref

    # --- checks -------------------------------------------------------------------------------
    def _check_host(self, scope: Scope, headers: dict[str, str]) -> OrangeError | None:
        st = self.state
        settings = st.settings
        raw = headers.get("host")
        if raw is None or "," in raw:
            return HostNotAllowed("the Host header is missing or repeated", details={"host": raw})
        parsed = _split_host(raw)
        via_socket = scope.get("client") is None
        if parsed is None or not host_allowed(
            parsed[0],
            parsed[1],
            server_port=st.port,
            via_socket=via_socket,
            extra_hosts=settings.extra_allowed_hosts,
            insecure_remote=settings.insecure_remote,
            bind_host=settings.host,
        ):
            return HostNotAllowed(
                "this server only answers requests addressed to 127.0.0.1 / localhost (DNS-rebinding defence)",
                details={"host": raw[:200]},
            )
        return None

    def _check_origin(self, path: str, headers: dict[str, str]) -> OrangeError | None:
        st = self.state
        settings = st.settings
        origin = headers.get("origin")
        if origin is not None:
            if "," in origin or origin.strip().lower() == "null":
                return OriginNotAllowed(
                    "cross-origin requests are not allowed", details={"origin": origin[:200]}
                )
            parts = urlsplit(origin.strip())
            if parts.scheme not in ("http", "https") or not parts.hostname or parts.path not in ("", "/"):
                return OriginNotAllowed(
                    "cross-origin requests are not allowed", details={"origin": origin[:200]}
                )
            try:
                origin_port = parts.port or (443 if parts.scheme == "https" else 80)
            except ValueError:
                return OriginNotAllowed(
                    "cross-origin requests are not allowed", details={"origin": origin[:200]}
                )
            if not host_allowed(
                parts.hostname.lower(),
                origin_port,
                server_port=st.port,
                via_socket=False,
                extra_hosts=settings.extra_allowed_hosts,
                insecure_remote=settings.insecure_remote,
                bind_host=settings.host,
            ):
                return OriginNotAllowed(
                    "cross-origin requests are not allowed", details={"origin": origin[:200]}
                )
        if path.startswith("/api/") or path == "/api":
            site = headers.get("sec-fetch-site", "").strip().lower()
            if site in ("cross-site", "same-site"):
                return OriginNotAllowed(
                    "cross-site requests are not allowed", details={"sec_fetch_site": site}
                )
        return None

    # --- ASGI ---------------------------------------------------------------------------------
    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        headers = _headers(scope)
        path: str = scope.get("path", "") or ""
        if scope["type"] == "websocket":
            # No websocket endpoints exist; refuse every upgrade before it reaches the router.
            await send({"type": "websocket.close", "code": 1008})
            return
        if scope["type"] != "http":  # pragma: no cover - unknown scope types
            await self.app(scope, receive, send)
            return

        method: str = scope.get("method", "GET").upper()
        error = self._check_host(scope, headers) or self._check_origin(path, headers)
        client = headers.get(CLIENT_HEADER, "").strip()
        if error is None and method in MUTATING_METHODS and not _CLIENT_RE.match(client):
            error = ClientHeaderMissing(
                "state-changing requests need the X-Orange-Client header",
                details={"header": "X-Orange-Client"},
            )
        principal: Principal | None = None
        is_api = path == "/api" or path.startswith("/api/")
        if error is None and is_api and (method, path.rstrip("/") or "/") not in PUBLIC_API:
            principal = self._authenticate(headers)
            if principal is None:
                error = AuthRequired("authentication required: run `orange web` or use the CLI token")
        if error is not None:
            response = error_response(error.http_status, error.code, error.message, error.details)
            await response(scope, receive, self._wrap_send(send, is_api))
            return
        limit = self.max_body_bytes
        if limit is not None:
            length = _content_length(headers)
            if length is not None and length > limit:
                response = error_response(
                    413,
                    "request_too_large",
                    f"the request body is larger than {limit} bytes",
                    {"limit": limit},
                    headers={"Connection": "close"},
                )
                await response(scope, receive, self._wrap_send(send, is_api))
                return
            receive = self._limited_receive(receive, limit)

        state = scope.setdefault("state", {})
        state["orange_principal"] = principal
        state["orange_client"] = client.lower() if client else None
        await self.app(scope, receive, self._wrap_send(send, is_api))

    @staticmethod
    def _limited_receive(receive: Receive, limit: int) -> Receive:
        total = 0

        async def limited() -> Message:
            nonlocal total
            message = await receive()
            if message["type"] == "http.request":
                total += len(message.get("body", b""))
                if total > limit:
                    raise BodyTooLarge(limit)
            return message

        return limited

    def _authenticate(self, headers: dict[str, str]) -> Principal | None:
        auth = self.state.auth
        token = _bearer(headers)
        if token is not None:
            return Principal(kind="bearer") if auth.check_token(token) else None
        return auth.check_session(_cookie(headers, COOKIE_NAME))

    @staticmethod
    def _wrap_send(send: Send, is_api: bool) -> Send:
        async def wrapped(message: Message) -> None:
            if message["type"] == "http.response.start":
                raw = list(message.get("headers") or [])
                present = {k.lower() for k, _ in raw}
                content_type = next((v for k, v in raw if k.lower() == b"content-type"), b"")

                def add(name: bytes, value: bytes) -> None:
                    if name not in present:
                        raw.append((name, value))

                add(b"x-content-type-options", b"nosniff")
                add(b"referrer-policy", b"no-referrer")
                add(b"x-frame-options", b"DENY")
                add(b"cross-origin-resource-policy", b"same-origin")
                add(b"cross-origin-opener-policy", b"same-origin")
                if is_api:
                    add(b"cache-control", b"no-store")
                if content_type.startswith(b"text/html"):
                    add(b"content-security-policy", CONTENT_SECURITY_POLICY.encode())
                message = {**message, "headers": raw}
            await send(message)

        return wrapped
