"""The compute-backend interface (plan D7, §5.10) — what every place that runs computations offers.

A *backend* is one machine or service that can run a :class:`~orange_core.compute.spec.RunSpec`:
this computer (``local``), a server reached over SSH (``ssh``), or a kind added by a plugin
(entry-point group ``orange.compute_backends``, see :mod:`orange_core.compute.registry`).

:class:`ComputeBackend` is a structural protocol; methods are synchronous (they run in a worker
thread of the server). In this release Orange does **not** run experiments: the built-in backends
implement :meth:`~ComputeBackend.describe` and :meth:`~ComputeBackend.check` for real, while
:meth:`~ComputeBackend.submit`, :meth:`~ComputeBackend.status`, :meth:`~ComputeBackend.logs`,
:meth:`~ComputeBackend.fetch` and :meth:`~ComputeBackend.cancel` raise
:class:`~orange_core.compute.errors.ExecutionNotAvailable` (results computed elsewhere are imported
with ``orange run import``). A plugin may implement them; Orange only calls them once the executor
exists, and it will ask the user before the first run on any backend.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

from orange_core.clock import utcnow
from orange_core.compute.errors import ExecutionNotAvailable
from orange_core.compute.record import GpuInfo
from orange_core.compute.spec import RunSpec

__all__ = [
    "IMPORT_COMMAND",
    "BackendCapabilities",
    "BackendInfo",
    "CheckReport",
    "ComputeBackend",
    "DescriptorBackend",
    "FetchResult",
    "LogChunk",
    "RunHandle",
    "RunState",
    "RunStatusReport",
]

#: What users do instead of automatic execution in this release.
IMPORT_COMMAND = "orange run import"


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)


class BackendCapabilities(_Model):
    """What a backend can do. ``execute`` is false for every built-in backend in this release."""

    execute: bool = False
    """``submit`` / ``status`` / ``logs`` / ``fetch`` / ``cancel`` work."""
    gpus: bool = False
    """The backend has (or may have) accelerators; filled in by :meth:`ComputeBackend.check`."""
    remote: bool = False
    """Runs happen on another machine (results have to be transferred)."""
    network_isolation: bool = False
    """The backend can enforce ``RunSpec.network_allowlist``."""
    gpu_kinds: list[str] = Field(default_factory=list)
    """``nvidia`` / ``apple`` / … found by the last check."""


class BackendInfo(_Model):
    """Static description of a backend (no I/O)."""

    id: str
    kind: str
    label: str | None = None
    host: str | None = None
    """Host name for remote backends (no user or port)."""
    builtin: bool = False
    """``local`` is built in and always present."""
    plugin: str | None = None
    """Distribution that provides a plugin kind."""
    execution: Literal["available", "planned"] = "planned"
    capabilities: BackendCapabilities = Field(default_factory=BackendCapabilities)


class CheckReport(_Model):
    """Result of :meth:`ComputeBackend.check`: can Orange reach the backend, and what is there?"""

    backend_id: str
    kind: str
    ok: bool
    """Reachable and the probe could be read."""
    reachable: bool
    latency_ms: int | None = None
    os: str | None = None
    arch: str | None = None
    python: str | None = None
    cpus: int | None = None
    memory_gb: float | None = None
    gpus: list[GpuInfo] = Field(default_factory=list)
    code: str | None = None
    """Error code when not ok (message key ``errors.<code>``)."""
    message: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    """Stable warning keys (``compute.warning.<key>``)."""
    checked_at: datetime = Field(default_factory=utcnow)


class RunState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


class RunHandle(_Model):
    """A run submitted to a backend."""

    backend_id: str
    run_id: str
    """Orange display id (``R0003``)."""
    remote_ref: str | None = None
    """The backend's own id (process id, job id …)."""
    submitted_at: datetime = Field(default_factory=utcnow)


class RunStatusReport(_Model):
    handle: RunHandle
    state: RunState = RunState.UNKNOWN
    exit_code: int | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    message: str | None = None


class LogChunk(_Model):
    """Part of a run's stdout/stderr, from ``offset`` (bytes) on."""

    offset: int = Field(ge=0)
    next_offset: int = Field(ge=0)
    text: str = ""
    eof: bool = False


class FetchResult(_Model):
    dest: str
    files: list[str] = Field(default_factory=list)
    bytes: int = Field(0, ge=0)


@runtime_checkable
class ComputeBackend(Protocol):
    """A place that runs computations. See the module docstring for the contract."""

    id: str
    kind: str

    def describe(self) -> BackendInfo:
        """Static description; never touches the network."""
        ...

    def check(self) -> CheckReport:
        """Reach the backend and report OS, Python, CPUs, memory and GPUs. Never raises for
        connection problems: they are reported with ``ok = False`` and an error ``code``."""
        ...

    def submit(self, spec: RunSpec, *, run_id: str) -> RunHandle: ...

    def status(self, handle: RunHandle) -> RunStatusReport: ...

    def logs(self, handle: RunHandle, offset: int = 0) -> LogChunk: ...

    def fetch(self, handle: RunHandle, dest: Path) -> FetchResult: ...

    def cancel(self, handle: RunHandle) -> None: ...


class DescriptorBackend:
    """Base of backends that can be described and checked but do not execute yet.

    Every execution method raises :class:`~orange_core.compute.errors.ExecutionNotAvailable`.
    Subclasses set ``id`` / ``kind`` and implement :meth:`describe` and :meth:`check`.
    """

    id: str
    kind: str

    def _not_available(self, operation: str) -> ExecutionNotAvailable:
        return ExecutionNotAvailable(
            f"running experiments on {self.id!r} is planned for a later version; "
            f"import results computed elsewhere with: {IMPORT_COMMAND}",
            details={
                "backend": self.id,
                "kind": self.kind,
                "operation": operation,
                "command": IMPORT_COMMAND,
            },
        )

    def describe(self) -> BackendInfo:  # pragma: no cover - overridden
        raise NotImplementedError

    def check(self) -> CheckReport:  # pragma: no cover - overridden
        raise NotImplementedError

    def submit(self, spec: RunSpec, *, run_id: str) -> RunHandle:
        raise self._not_available("submit")

    def status(self, handle: RunHandle) -> RunStatusReport:
        raise self._not_available("status")

    def logs(self, handle: RunHandle, offset: int = 0) -> LogChunk:
        raise self._not_available("logs")

    def fetch(self, handle: RunHandle, dest: Path) -> FetchResult:
        raise self._not_available("fetch")

    def cancel(self, handle: RunHandle) -> None:
        raise self._not_available("cancel")
