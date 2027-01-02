"""Server settings and process-wide privacy defaults (plan §5.17, §5.18).

:class:`ServerSettings` is what ``python -m orange_server`` and :func:`~orange_server.app.create_app`
receive. :func:`apply_privacy_env` switches off the telemetry / banners of every dependency before
they are imported (zero telemetry by default, plan §5.18).
"""

from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from orange_core.errors import OrangeError
from orange_core.llm_cache import ENV_LLM_CACHE, ENV_LLM_CACHE_DIR, LlmCacheMode, parse_mode
from orange_core.paths import orange_home

__all__ = [
    "ENV_RUNTIME",
    "LOOPBACK_NAMES",
    "PRIVACY_ENV_DEFAULTS",
    "InsecureBind",
    "RuntimeMode",
    "ServerSettings",
    "apply_privacy_env",
    "default_web_root",
    "is_ip_literal",
    "is_loopback_host",
]

ENV_RUNTIME = "ORANGE_RUNTIME"

RuntimeMode = Literal["real", "demo"]

#: Host names that always mean "this machine".
LOOPBACK_NAMES = frozenset({"127.0.0.1", "localhost", "::1"})

#: Environment defaults applied at start-up (``setdefault``: an explicit user value wins, except the
#: ones that would *enable* telemetry, which Orange never turns on itself).
PRIVACY_ENV_DEFAULTS: dict[str, str] = {
    # pydantic-ai prints an ASCII banner on the first agent run (pollutes CLI output)
    "PYDANTIC_AI_NO_BANNER": "1",
    # Hugging Face Hub (embedding / tokenizer downloads)
    "HF_HUB_DISABLE_TELEMETRY": "1",
    "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1",
    "DISABLE_TELEMETRY": "1",
    "DO_NOT_TRACK": "1",
    # OpenTelemetry SDKs / exporters (Logfire, FastAPI native telemetry, DBOS OTLP)
    "OTEL_SDK_DISABLED": "true",
    "OTEL_TRACES_EXPORTER": "none",
    "OTEL_METRICS_EXPORTER": "none",
    "OTEL_LOGS_EXPORTER": "none",
    "FASTAPI_OTEL_AUTO_CONFIGURE": "false",
    "LOGFIRE_SEND_TO_LOGFIRE": "false",
    "LOGFIRE_CONSOLE": "false",
    # generic analytics switches honoured by several ML libraries (LanceDB 0.41 only has OTel,
    # covered above)
    "ANONYMIZED_TELEMETRY": "False",
    "SCARF_NO_ANALYTICS": "true",
    "TOKENIZERS_PARALLELISM": "false",
}


class InsecureBind(OrangeError):
    """Binding a non-loopback address was requested without ``--insecure-remote`` (plan §5.17 item 5)."""

    code = "server.insecure_bind"
    http_status = 400


def apply_privacy_env(environ: dict[str, str] | os._Environ[str] | None = None) -> dict[str, str]:
    """Set :data:`PRIVACY_ENV_DEFAULTS` (only where unset) and remove ``DBOS__CLOUD`` (Conductor).

    Returns the variables that were set by this call.
    """
    env = os.environ if environ is None else environ
    applied: dict[str, str] = {}
    for key, value in PRIVACY_ENV_DEFAULTS.items():
        if key not in env:
            env[key] = value
            applied[key] = value
    env.pop("DBOS__CLOUD", None)  # never connect to DBOS Conductor
    return applied


def is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


def is_loopback_host(host: str) -> bool:
    """True for ``localhost`` and loopback IP literals (``127.0.0.0/8``, ``::1``)."""
    name = host.strip().strip("[]").lower()
    if name == "localhost":
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def default_web_root() -> Path:
    """``orange_server/static`` (filled by ``scripts/build_web.sh``)."""
    return Path(__file__).resolve().parent / "static"


def _runtime_from_env() -> RuntimeMode:
    return "demo" if os.environ.get(ENV_RUNTIME, "").strip().lower() == "demo" else "real"


def _llm_cache_from_env() -> str:
    return os.environ.get(ENV_LLM_CACHE, "") or "off"


def _llm_cache_dir_from_env() -> Path | None:
    value = os.environ.get(ENV_LLM_CACHE_DIR, "").strip()
    return Path(value) if value else None


@dataclass
class ServerSettings:
    """How the server runs.

    ``port=0`` picks the port of the last start, or a free one, when the server binds; the bound port is then known from
    :attr:`orange_server.state.AppState.port`. ``extra_allowed_hosts`` adds ``Host`` header names
    (without port) to the allow-list, e.g. for an SSH-tunnel alias.

    ``llm_cache`` (``ORANGE_LLM_CACHE``: off | record | replay | reuse, default **off**) puts the
    background jobs' model calls behind the LLM request cache (:mod:`orange_core.llm_cache`) - for
    tests, evals and development only, never for real use. ``llm_cache_dir``
    (``ORANGE_LLM_CACHE_DIR``) shares one store between workspaces; default: each workspace's
    ``.orange-cache/llm``.
    """

    host: str = "127.0.0.1"
    port: int = 0
    home: Path = field(default_factory=lambda: orange_home())
    insecure_remote: bool = False
    runtime_mode: RuntimeMode = field(default_factory=_runtime_from_env)
    web_root: Path | None = None
    dbos_enabled: bool = True
    extra_allowed_hosts: tuple[str, ...] = ()
    session_ttl_s: float = 12 * 3600.0
    code_ttl_s: float = 120.0
    llm_cache: LlmCacheMode = field(default_factory=_llm_cache_from_env)  # type: ignore[assignment]
    llm_cache_dir: Path | None = field(default_factory=_llm_cache_dir_from_env)

    def __post_init__(self) -> None:
        self.home = Path(self.home).expanduser().absolute()
        if self.web_root is not None:
            self.web_root = Path(self.web_root).expanduser().absolute()
        if self.runtime_mode not in ("real", "demo"):
            raise ValueError(f"runtime_mode must be 'real' or 'demo', got {self.runtime_mode!r}")
        self.llm_cache = parse_mode(self.llm_cache)
        if self.llm_cache_dir is not None:
            self.llm_cache_dir = Path(self.llm_cache_dir).expanduser().absolute()
        if not 0 <= int(self.port) <= 65535:
            raise ValueError(f"port must be 0..65535, got {self.port!r}")

    @property
    def effective_web_root(self) -> Path:
        return self.web_root if self.web_root is not None else default_web_root()

    @property
    def loopback_only(self) -> bool:
        return is_loopback_host(self.host)

    def check_bind(self) -> None:
        """Refuse a non-loopback bind address unless ``insecure_remote`` (plan §5.17 item 5)."""
        if not self.loopback_only and not self.insecure_remote:
            raise InsecureBind(
                f"refusing to listen on {self.host!r}: Orange only listens on 127.0.0.1. Use an SSH tunnel, "
                "or pass --insecure-remote together with --host if you really want this",
                details={"host": self.host},
            )
