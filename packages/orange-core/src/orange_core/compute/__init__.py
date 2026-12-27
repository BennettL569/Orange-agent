"""Compute: where experiments run (plan D7, §5.10). Framework-free.

This release defines the interfaces and leaves execution out on purpose (see ``docs/dev/COMPUTE.md``):

* :mod:`~orange_core.compute.spec` — :class:`RunSpec`, the backend-neutral description of a run;
* :mod:`~orange_core.compute.record` — :class:`RunRecord`, the ``run.json`` schema with provenance;
* :mod:`~orange_core.compute.backend` — the :class:`ComputeBackend` protocol and its result models;
* :mod:`~orange_core.compute.local` / :mod:`~orange_core.compute.ssh` — the built-in backends
  (``describe`` / ``check`` work; execution raises :class:`ExecutionNotAvailable`);
* :mod:`~orange_core.compute.registry` — built-in kinds + plugins (entry points
  ``orange.compute_backends``);
* :mod:`~orange_core.compute.manage` — ``[compute.backends.<id>]`` in the app config.

Results computed elsewhere enter Orange through :mod:`orange_core.experiments` (``orange run import``).
"""

from __future__ import annotations

from orange_core.compute.backend import (
    IMPORT_COMMAND,
    BackendCapabilities,
    BackendInfo,
    CheckReport,
    ComputeBackend,
    DescriptorBackend,
    FetchResult,
    LogChunk,
    RunHandle,
    RunState,
    RunStatusReport,
)
from orange_core.compute.errors import (
    BackendExists,
    BackendNotFound,
    BackendPluginFailed,
    BuiltinBackend,
    ComputeError,
    ExecutionNotAvailable,
    InvalidBackendConfig,
    InvalidRunSpec,
    SshError,
    UnknownBackendKind,
)
from orange_core.compute.local import LOCAL_BACKEND_ID, LocalBackend, local_hardware
from orange_core.compute.manage import (
    BackendView,
    backend_view,
    check_backend,
    get_backend,
    known_backend_ids,
    list_backends,
    project_default_backend,
    remove_backend,
    save_backend,
)
from orange_core.compute.record import (
    PROVENANCE_FIELDS,
    RETIRED_PROVENANCE_FIELDS,
    RUN_RECORD_VERSION,
    BackendRef,
    FileEntry,
    GpuInfo,
    Hardware,
    Provenance,
    RunCost,
    RunRecord,
    RunSource,
    current_provenance,
    missing_provenance,
    status_from_exit_code,
)
from orange_core.compute.registry import (
    BUILTIN_KINDS,
    ENTRY_POINT_GROUP,
    KindInfo,
    available_kinds,
    create_backend,
    register_kind,
    unregister_kind,
)
from orange_core.compute.spec import (
    RUN_SPEC_VERSION,
    EnvLock,
    Resources,
    RunBudget,
    RunSpec,
    check_relative_path,
    check_workspace_path,
    normalize_sha256,
    parse_run_spec,
)
from orange_core.compute.ssh import SshBackend, build_ssh_argv, classify_ssh_failure

__all__ = [
    "BUILTIN_KINDS",
    "ENTRY_POINT_GROUP",
    "IMPORT_COMMAND",
    "LOCAL_BACKEND_ID",
    "PROVENANCE_FIELDS",
    "RETIRED_PROVENANCE_FIELDS",
    "RUN_RECORD_VERSION",
    "RUN_SPEC_VERSION",
    "BackendCapabilities",
    "BackendExists",
    "BackendInfo",
    "BackendNotFound",
    "BackendPluginFailed",
    "BackendRef",
    "BackendView",
    "BuiltinBackend",
    "CheckReport",
    "ComputeBackend",
    "ComputeError",
    "DescriptorBackend",
    "EnvLock",
    "ExecutionNotAvailable",
    "FetchResult",
    "FileEntry",
    "GpuInfo",
    "Hardware",
    "InvalidBackendConfig",
    "InvalidRunSpec",
    "KindInfo",
    "LocalBackend",
    "LogChunk",
    "Provenance",
    "Resources",
    "RunBudget",
    "RunCost",
    "RunHandle",
    "RunRecord",
    "RunSource",
    "RunSpec",
    "RunState",
    "RunStatusReport",
    "SshBackend",
    "SshError",
    "UnknownBackendKind",
    "available_kinds",
    "backend_view",
    "build_ssh_argv",
    "check_backend",
    "check_relative_path",
    "check_workspace_path",
    "classify_ssh_failure",
    "create_backend",
    "current_provenance",
    "get_backend",
    "known_backend_ids",
    "list_backends",
    "local_hardware",
    "missing_provenance",
    "normalize_sha256",
    "parse_run_spec",
    "project_default_backend",
    "register_kind",
    "remove_backend",
    "save_backend",
    "status_from_exit_code",
    "unregister_kind",
]
