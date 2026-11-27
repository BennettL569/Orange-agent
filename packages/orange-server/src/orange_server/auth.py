"""Credentials of the local server (plan §5.17 item 4).

* **Token** — ``secrets.token_urlsafe(32)``, written to ``~/.orange/server.json`` (0600) and sent by
  the CLI as ``Authorization: Bearer <token>``. It never appears in URLs or logs (it is registered
  with :func:`orange_core.secrets.register_secret_value`, so the log redaction masks it).
* **One-time codes** — minted by ``POST /api/auth/code`` (bearer only) for ``orange web``; valid
  for 120 s and exactly one exchange.
* **Sessions** — ``POST /api/auth/session {code}`` sets the HttpOnly ``SameSite=Strict`` cookie
  ``orange_session``; sessions live in memory (12 h) and end with the server process.

All comparisons are constant-time; codes and session ids are stored hashed.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from orange_core.secrets import register_secret_value

__all__ = ["COOKIE_NAME", "AuthState", "Principal"]

COOKIE_NAME = "orange_session"


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Principal:
    """Who made a request: ``kind`` is ``bearer`` (CLI token) or ``session`` (web cookie)."""

    kind: str
    session_id_hash: str | None = None


@dataclass
class AuthState:
    """Token, one-time codes and sessions of one server process (thread-safe)."""

    token: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    code_ttl_s: float = 120.0
    session_ttl_s: float = 12 * 3600.0
    clock: Callable[[], float] = time.monotonic
    _codes: dict[str, float] = field(default_factory=dict, repr=False)
    _sessions: dict[str, float] = field(default_factory=dict, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def __post_init__(self) -> None:
        register_secret_value(self.token)

    def __repr__(self) -> str:  # never print the token
        return f"<AuthState codes={len(self._codes)} sessions={len(self._sessions)}>"

    # --- bearer token -------------------------------------------------------------------------
    def check_token(self, presented: str | None) -> bool:
        if not presented:
            return False
        return hmac.compare_digest(presented.encode("utf-8"), self.token.encode("utf-8"))

    # --- one-time codes -----------------------------------------------------------------------
    def _purge(self, now: float) -> None:
        for table in (self._codes, self._sessions):
            for key in [k for k, exp in table.items() if exp <= now]:
                del table[key]

    def mint_code(self) -> str:
        """A fresh single-use code (URL-safe, 32 random bytes)."""
        code = secrets.token_urlsafe(32)
        now = self.clock()
        with self._lock:
            self._purge(now)
            self._codes[_digest(code)] = now + self.code_ttl_s
        register_secret_value(code)
        return code

    def consume_code(self, code: str | None) -> bool:
        """True exactly once per valid, unexpired code."""
        if not code or not isinstance(code, str) or len(code) > 256:
            return False
        key = _digest(code)
        now = self.clock()
        with self._lock:
            expires = self._codes.pop(key, None)
            self._purge(now)
        return expires is not None and expires > now

    # --- sessions -----------------------------------------------------------------------------
    def create_session(self) -> str:
        sid = secrets.token_urlsafe(32)
        now = self.clock()
        with self._lock:
            self._purge(now)
            self._sessions[_digest(sid)] = now + self.session_ttl_s
        register_secret_value(sid)
        return sid

    def check_session(self, sid: str | None) -> Principal | None:
        if not sid or len(sid) > 256:
            return None
        key = _digest(sid)
        now = self.clock()
        with self._lock:
            expires = self._sessions.get(key)
            if expires is None:
                return None
            if expires <= now:
                del self._sessions[key]
                return None
        return Principal(kind="session", session_id_hash=key)

    def revoke_session(self, sid: str | None) -> bool:
        if not sid:
            return False
        with self._lock:
            return self._sessions.pop(_digest(sid), None) is not None

    def revoke_all(self) -> None:
        with self._lock:
            self._codes.clear()
            self._sessions.clear()

    @property
    def active_sessions(self) -> int:
        now = self.clock()
        with self._lock:
            self._purge(now)
            return len(self._sessions)
