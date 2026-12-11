"""Secrets (API keys) and log redaction (plan §5.9, §5.17).

* Config files only hold **key ids** (``key_ref``, e.g. ``"deepseek"``); values live in a
  :class:`SecretStore`.
* Backends: the OS keyring (service ``"orange"``) by default; :class:`EncryptedFileBackend`
  (passphrase-encrypted ``~/.orange/secrets.enc``) for headless Linux without a keyring;
  :class:`MemoryBackend` for tests.
* ``ORANGE_SECRET_<KEY_REF>`` environment variables override every backend (CI); the variable name is
  the key id upper-cased with every non-alphanumeric character replaced by ``_``.
* ``ORANGE_SECRETS_BACKEND=keyring|file|memory`` forces a backend.
* Values are never logged; every value read through a store is also registered with :func:`redact`
  so it is masked wherever it would appear in logs.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from orange_core.errors import NotFoundError, OrangeError, ValidationFailed

__all__ = [
    "ENV_BACKEND",
    "ENV_PASSPHRASE",
    "ENV_PREFIX",
    "EncryptedFileBackend",
    "EnvBackend",
    "InvalidKeyRef",
    "KeyringBackend",
    "MemoryBackend",
    "RedactingFilter",
    "SecretBackend",
    "SecretNotFound",
    "SecretStore",
    "SecretsBadPassphrase",
    "SecretsUnavailable",
    "UnavailableBackend",
    "default_backend",
    "env_var_name",
    "install_log_redaction",
    "is_sensitive_key",
    "redact",
    "redact_json_value",
    "register_secret_value",
]

log = logging.getLogger(__name__)

ENV_PREFIX = "ORANGE_SECRET_"
ENV_BACKEND = "ORANGE_SECRETS_BACKEND"
ENV_PASSPHRASE = "ORANGE_SECRETS_PASSPHRASE"
KEYRING_SERVICE = "orange"
_KEY_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@\-]{0,127}$")


class SecretsUnavailable(OrangeError):
    code = "secrets.unavailable"
    http_status = 503


class SecretsBadPassphrase(SecretsUnavailable):
    code = "secrets.bad_passphrase"


class SecretNotFound(NotFoundError):
    code = "secrets.not_found"


class InvalidKeyRef(OrangeError):
    code = "secrets.invalid_ref"
    http_status = 422


# ============================================================================================
# redaction
# ============================================================================================

_MASK = "[REDACTED]"
_TOKEN_CHARS = r"A-Za-z0-9._~+/=\-"
#: Orange's own opaque ids (``trace_01J…``, ``explore_01J…``; see :mod:`orange_core.ids`) are never secrets.
_ORANGE_ID_RE = re.compile(r"[a-z][a-z0-9]{0,15}_[0-9A-HJKMNP-TV-Z]{26}")


def _looks_like_name(token: str) -> bool:
    """Dash-separated words such as ``Qwen3-Coder-480B-A35B-Instruct-FP8`` (model / dataset names).

    Random base64url tokens rarely contain three ``-`` that also split them into short words.
    """
    parts = token.split("-")
    return len(parts) >= 4 and all(0 < len(part) <= 10 for part in parts)


def _is_basic_credentials(token: str) -> bool:
    """``token`` is base64 of printable ``user:password`` (the payload of HTTP Basic auth)."""
    try:
        decoded = base64.b64decode(token + "=" * (-len(token) % 4), validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return False
    return ":" in decoded and decoded.isprintable()


def _mask_auth_scheme(match: re.Match[str]) -> str:
    scheme, space, token = match.group(1), match.group(2), match.group(3)
    token_shaped = any(ch.isdigit() or ch == "=" for ch in token)
    if token_shaped or (scheme.lower() == "basic" and _is_basic_credentials(token)):
        return f"{scheme}{space}{_MASK}"
    return match.group(0)


def _mask_token(match: re.Match[str]) -> str:
    token = match.group(0)
    if _ORANGE_ID_RE.fullmatch(token) or _looks_like_name(token):
        return token
    return _MASK


_PATTERNS: list[tuple[re.Pattern[str], Any]] = [
    # credentials in a URL: scheme://user:password@host (proxy and mirror URLs in install logs). The
    # password may contain a raw "@": everything up to the last "@" before the host is masked.
    (re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://)[^\s/?#@:'\"<>]+:[^\s/?#'\"<>]*@"), rf"\1{_MASK}@"),
    # Authorization / Proxy-Authorization headers (any scheme)
    (
        re.compile(
            r"(?i)\b((?:proxy-)?authorization[\"']?\s*[:=]\s*[\"']?\s*(?:(?:bearer|basic|token)\s+)?)"
            r"[^\s\"',;]{6,}"
        ),
        rf"\1{_MASK}",
    ),
    # "Bearer <token>" / "Basic <token>" elsewhere: only token-shaped values (a digit or base64
    # padding, or base64 of "user:password"), so English such as "a basic understanding" or
    # "bearer instruments" survives.
    (re.compile(rf"\b([Bb]earer|BEARER|[Bb]asic|BASIC)(\s+)([{_TOKEN_CHARS}]{{8,}})"), _mask_auth_scheme),
    # key = value / "key": "value" pairs
    (
        re.compile(
            r"(?i)\b((?:x[-_])?api[-_]?key|apikey|access[-_]?token|refresh[-_]?token|auth[-_]?token|id[-_]?token"
            r"|client[-_]?secret|secret[-_]?key|secret|password|passwd|passphrase|token)"
            r"(\"?'?\s*[:=]\s*\"?'?)([^\s\"'&,;}]+)"
        ),
        rf"\1\2{_MASK}",
    ),
    # well-known key formats
    (re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_\-]{8,}"), f"sk-{_MASK}"),
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]{5,}"), _MASK),  # JWT
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}"), _MASK),  # Google
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}"), _MASK),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}"), _MASK),  # Slack
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), _MASK),  # AWS access key id
    # long hex strings (≥ 32 chars)
    (re.compile(r"\b[0-9a-fA-F]{32,}\b"), _MASK),
    # long base64 / base64url-like tokens mixing upper, lower and digits (≥ 32 chars, no '/' so
    # that file paths survive) — except Orange ids and dash-separated names (see _mask_token)
    (
        re.compile(
            r"(?<![A-Za-z0-9+_\-])(?=[A-Za-z0-9+_\-]*[0-9])(?=[A-Za-z0-9+_\-]*[A-Z])(?=[A-Za-z0-9+_\-]*[a-z])"
            r"[A-Za-z0-9+_\-]{32,}={0,2}"
        ),
        _mask_token,
    ),
]

_known_values: set[str] = set()
_known_lock = threading.Lock()
_MIN_KNOWN_LEN = 6


def register_secret_value(value: str) -> None:
    """Mask this exact value in every future :func:`redact` call (values shorter than 6 chars are ignored)."""
    if value and len(value) >= _MIN_KNOWN_LEN:
        with _known_lock:
            _known_values.add(value)


def redact(text: str) -> str:
    """Mask API keys, bearer tokens, ``key=value`` secrets, URL credentials (``scheme://user:password@``),
    long hex/base64 tokens and registered values."""
    if not text:
        return text
    with _known_lock:
        known = sorted(_known_values, key=len, reverse=True)
    for value in known:
        if value in text:
            text = text.replace(value, _MASK)
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text


#: The key names the ``key = value`` pattern masks (plus the authorization headers), as a whole-key
#: test: a JSON object field with one of these names holds a secret whatever its value's type.
_SENSITIVE_KEY_RE = re.compile(
    r"(?:x[-_])?api[-_]?key|apikey|access[-_]?token|refresh[-_]?token|auth[-_]?token|id[-_]?token"
    r"|client[-_]?secret|secret[-_]?key|secret|password|passwd|passphrase|token"
    r"|(?:proxy[-_])?authorization",
    re.IGNORECASE,
)


def is_sensitive_key(name: str) -> bool:
    """Whether ``name`` is a secret-bearing key (``api_key``, ``password``, ``token``, ``authorization``…,
    case-insensitive with ``-``/``_`` variants) — the same names :func:`redact` masks in ``key=value``."""
    return _SENSITIVE_KEY_RE.fullmatch(name.strip()) is not None


def redact_json_value(value: Any) -> Any:
    """Structurally redact a parsed JSON value, keeping its shape (and so re-serializing to valid JSON).

    A dict field whose key :func:`is_sensitive_key` has its whole value replaced by the mask (whatever
    its type — string, number, bool, list or dict); other fields recurse, and every string value (and
    key) passes through :func:`redact`. Non-string scalars are left as they are.
    """
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            out[redact(name)] = _MASK if is_sensitive_key(name) else redact_json_value(item)
        return out
    if isinstance(value, list):
        return [redact_json_value(item) for item in value]
    return value


class RedactingFilter(logging.Filter):
    """Logging filter that applies :func:`redact` to the formatted message (and exception text)."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # pragma: no cover - malformed log call; leave it to the handler
            return True
        record.msg = redact(message)
        record.args = None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        return True


def install_log_redaction(logger: logging.Logger | None = None) -> RedactingFilter:
    """Attach a :class:`RedactingFilter` to every handler of ``logger`` (default: root logger)."""
    target = logger or logging.getLogger()
    flt = RedactingFilter()
    for handler in target.handlers:
        if not any(isinstance(f, RedactingFilter) for f in handler.filters):
            handler.addFilter(flt)
    return flt


# ============================================================================================
# backends
# ============================================================================================


def _check_ref(key_ref: str) -> str:
    if not isinstance(key_ref, str) or not _KEY_REF_RE.match(key_ref):
        raise InvalidKeyRef(
            "key ids are 1-128 characters: letters, digits and . _ : @ -",
            details={"key_ref": str(key_ref)[:64]},
        )
    return key_ref


def env_var_name(key_ref: str) -> str:
    """``"openai.main"`` → ``"ORANGE_SECRET_OPENAI_MAIN"``."""
    return ENV_PREFIX + re.sub(r"[^A-Za-z0-9]", "_", key_ref).upper()


@runtime_checkable
class SecretBackend(Protocol):
    name: str

    def get(self, key_ref: str) -> str | None: ...

    def set(self, key_ref: str, value: str) -> None: ...

    def delete(self, key_ref: str) -> bool: ...


class MemoryBackend:
    """In-process store (tests). :meth:`shared` returns one process-wide instance."""

    name = "memory"
    _shared: MemoryBackend | None = None
    _shared_lock = threading.Lock()

    def __init__(self, initial: dict[str, str] | None = None) -> None:
        self._data: dict[str, str] = dict(initial or {})
        self._lock = threading.Lock()

    @classmethod
    def shared(cls) -> MemoryBackend:
        with cls._shared_lock:
            if cls._shared is None:
                cls._shared = cls()
            return cls._shared

    @classmethod
    def reset_shared(cls) -> None:
        with cls._shared_lock:
            cls._shared = None

    def get(self, key_ref: str) -> str | None:
        with self._lock:
            return self._data.get(key_ref)

    def set(self, key_ref: str, value: str) -> None:
        with self._lock:
            self._data[key_ref] = value

    def delete(self, key_ref: str) -> bool:
        with self._lock:
            return self._data.pop(key_ref, None) is not None

    def __repr__(self) -> str:
        return f"<MemoryBackend {len(self._data)} key(s)>"


class EnvBackend:
    """Read-only ``ORANGE_SECRET_*`` overrides."""

    name = "env"

    def __init__(self, environ: dict[str, str] | None = None) -> None:
        self._environ = environ

    def get(self, key_ref: str) -> str | None:
        environ = os.environ if self._environ is None else self._environ
        value = environ.get(env_var_name(key_ref))
        return value or None

    def set(self, key_ref: str, value: str) -> None:
        raise SecretsUnavailable("environment overrides are read-only", details={"key_ref": key_ref})

    def delete(self, key_ref: str) -> bool:
        raise SecretsUnavailable("environment overrides are read-only", details={"key_ref": key_ref})


def _keyring_usable(impl: Any) -> bool:
    module = type(impl).__module__
    if module.startswith(("keyring.backends.fail", "keyring.backends.null")):
        return False
    if module.startswith("keyring.backends.chainer"):
        return bool(getattr(impl, "backends", None))
    return True


class KeyringBackend:
    """OS keyring (macOS Keychain, Windows Credential Locker, Secret Service / KWallet on Linux)."""

    name = "keyring"

    def __init__(self, service: str = KEYRING_SERVICE, keyring_impl: Any = None) -> None:
        self.service = service
        self._impl = keyring_impl

    def _backend(self) -> Any:
        if self._impl is None:
            import keyring

            self._impl = keyring.get_keyring()
        return self._impl

    def available(self) -> bool:
        try:
            return _keyring_usable(self._backend())
        except Exception:  # pragma: no cover - broken keyring installations
            return False

    def _call(self, op: str, *args: Any) -> Any:
        import keyring.errors

        try:
            return getattr(self._backend(), op)(self.service, *args)
        except keyring.errors.PasswordDeleteError:
            raise
        except keyring.errors.KeyringError as exc:
            raise SecretsUnavailable(
                f"keyring backend failed ({type(exc).__name__}); set {ENV_PREFIX}<ID> or fix the keyring",
                details={"backend": type(self._backend()).__name__},
            ) from exc

    def get(self, key_ref: str) -> str | None:
        return self._call("get_password", key_ref)

    def set(self, key_ref: str, value: str) -> None:
        self._call("set_password", key_ref, value)

    def delete(self, key_ref: str) -> bool:
        import keyring.errors

        if self.get(key_ref) is None:
            return False
        try:
            self._call("delete_password", key_ref)
        except keyring.errors.PasswordDeleteError:
            return False
        return True


class EncryptedFileBackend:
    """Passphrase-encrypted JSON file (headless Linux fallback).

    Format: ``{"v": 1, "kdf": "scrypt", "n", "r", "p", "salt": b64, "token": Fernet(json)}``; the
    Fernet key is derived from the passphrase with scrypt. Requires the ``cryptography`` package.
    """

    name = "file"

    def __init__(self, path: Path, passphrase: str, *, kdf_n: int = 2**15) -> None:
        if not passphrase:
            raise SecretsUnavailable(
                f"the encrypted key file needs a passphrase (set {ENV_PASSPHRASE})",
                details={"path": str(path)},
            )
        try:
            import cryptography.fernet  # noqa: F401
        except ImportError as exc:
            raise SecretsUnavailable(
                "no keyring backend and the 'cryptography' package is not installed: set the key with "
                f"{ENV_PREFIX}<ID>, install a keyring backend (e.g. gnome-keyring / keyrings.alt), "
                "or install 'cryptography' to use an encrypted key file",
            ) from exc
        self.path = Path(path)
        self._passphrase = passphrase
        self._kdf_n = kdf_n
        self._lock = threading.Lock()

    def __repr__(self) -> str:
        return f"<EncryptedFileBackend {self.path}>"

    def _fernet(self, salt: bytes, n: int, r: int, p: int) -> Any:
        from cryptography.fernet import Fernet
        from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

        key = Scrypt(salt=salt, length=32, n=n, r=r, p=p).derive(self._passphrase.encode("utf-8"))
        return Fernet(base64.urlsafe_b64encode(key))

    def _read(self) -> dict[str, str]:
        from cryptography.fernet import InvalidToken

        try:
            envelope = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise SecretsUnavailable(f"{self.path} is damaged", details={"path": str(self.path)}) from exc
        try:
            fernet = self._fernet(
                base64.b64decode(envelope["salt"]), envelope["n"], envelope["r"], envelope["p"]
            )
            data = json.loads(fernet.decrypt(envelope["token"].encode("ascii")))
        except InvalidToken as exc:
            raise SecretsBadPassphrase(
                "wrong passphrase for the encrypted key file", details={"path": str(self.path)}
            ) from exc
        except (KeyError, ValueError, TypeError) as exc:
            raise SecretsUnavailable(f"{self.path} is damaged", details={"path": str(self.path)}) from exc
        return data if isinstance(data, dict) else {}

    def _write(self, data: dict[str, str]) -> None:
        salt = os.urandom(16)
        n, r, p = self._kdf_n, 8, 1
        token = self._fernet(salt, n, r, p).encrypt(json.dumps(data).encode("utf-8")).decode("ascii")
        envelope = {
            "v": 1,
            "kdf": "scrypt",
            "n": n,
            "r": r,
            "p": p,
            "salt": base64.b64encode(salt).decode(),
            "token": token,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, tmp = tempfile.mkstemp(prefix=".secrets.", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(envelope, fh)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def get(self, key_ref: str) -> str | None:
        with self._lock:
            return self._read().get(key_ref)

    def set(self, key_ref: str, value: str) -> None:
        with self._lock:
            data = self._read()
            data[key_ref] = value
            self._write(data)

    def delete(self, key_ref: str) -> bool:
        with self._lock:
            data = self._read()
            if data.pop(key_ref, None) is None:
                return False
            self._write(data)
            return True


class UnavailableBackend:
    """Placeholder when no secure storage exists: reads find nothing, writes explain what to do."""

    name = "unavailable"

    def __init__(self, reason: str) -> None:
        self.reason = reason

    def get(self, key_ref: str) -> str | None:
        return None

    def set(self, key_ref: str, value: str) -> None:
        raise SecretsUnavailable(self.reason, details={"key_ref": key_ref})

    def delete(self, key_ref: str) -> bool:
        return False


def default_backend() -> SecretBackend:
    """Pick the storage backend: ``ORANGE_SECRETS_BACKEND`` if set, else keyring, else (headless Linux
    with ``ORANGE_SECRETS_PASSPHRASE``) the encrypted file, else an explanatory unavailable backend."""
    forced = os.environ.get(ENV_BACKEND, "").strip().lower()
    if forced == "memory":
        return MemoryBackend.shared()
    if forced in ("file", "encrypted-file"):
        from orange_core.paths import home_paths

        return EncryptedFileBackend(home_paths().secrets_file, os.environ.get(ENV_PASSPHRASE, ""))
    keyring_backend = KeyringBackend()
    if forced == "keyring":
        return keyring_backend
    if forced:
        raise SecretsUnavailable(f"unknown {ENV_BACKEND}={forced!r} (use keyring, file or memory)")
    if keyring_backend.available():
        return keyring_backend
    hint = (
        f"no usable keyring backend: set keys with {ENV_PREFIX}<ID> environment variables, install a keyring "
        "backend (e.g. gnome-keyring or keyrings.alt)"
    )
    if sys.platform.startswith("linux") and os.environ.get(ENV_PASSPHRASE):
        from orange_core.paths import home_paths

        return EncryptedFileBackend(home_paths().secrets_file, os.environ[ENV_PASSPHRASE])
    return UnavailableBackend(hint + f", or set {ENV_PASSPHRASE} to use an encrypted key file")


# ============================================================================================
# store
# ============================================================================================


class SecretStore:
    """Secret lookup by key id: environment override first, then the backend."""

    def __init__(
        self,
        backend: SecretBackend | None = None,
        *,
        env_override: bool = True,
        environ: dict[str, str] | None = None,
    ):
        self._backend = backend
        self._env = EnvBackend(environ) if env_override else None

    @property
    def backend(self) -> SecretBackend:
        if self._backend is None:
            self._backend = default_backend()
        return self._backend

    def __repr__(self) -> str:
        return f"<SecretStore backend={getattr(self._backend, 'name', 'auto')}>"

    def get(self, key_ref: str) -> str | None:
        """The secret value, or ``None`` if not configured."""
        _check_ref(key_ref)
        value = self._env.get(key_ref) if self._env else None
        if value is None:
            value = self.backend.get(key_ref)
        if value:
            register_secret_value(value)
        return value or None

    def require(self, key_ref: str) -> str:
        value = self.get(key_ref)
        if value is None:
            raise SecretNotFound(
                f"no secret stored for {key_ref!r}",
                details={"key_ref": key_ref, "env": env_var_name(key_ref)},
            )
        return value

    def source(self, key_ref: str) -> str | None:
        """Where the value comes from: ``"env"``, the backend name, or ``None``."""
        _check_ref(key_ref)
        if self._env and self._env.get(key_ref) is not None:
            return "env"
        if self.backend.get(key_ref) is not None:
            return self.backend.name
        return None

    def has(self, key_ref: str) -> bool:
        return self.source(key_ref) is not None

    def set(self, key_ref: str, value: str) -> None:
        _check_ref(key_ref)
        if not value:
            raise ValidationFailed("refusing to store an empty secret", details={"key_ref": key_ref})
        self.backend.set(key_ref, value)
        register_secret_value(value)
        log.info("stored secret %r in %s", key_ref, self.backend.name)

    def delete(self, key_ref: str) -> bool:
        _check_ref(key_ref)
        removed = self.backend.delete(key_ref)
        if removed:
            log.info("deleted secret %r from %s", key_ref, self.backend.name)
        return removed
