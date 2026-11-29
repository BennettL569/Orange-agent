"""Compute errors (stable codes; messages in ``content/locales/<loc>/errors.compute.json``)."""

from __future__ import annotations

from orange_core.errors import ConflictError, NotFoundError, OrangeError, ValidationFailed

__all__ = [
    "BackendExists",
    "BackendNotFound",
    "BackendPluginFailed",
    "BuiltinBackend",
    "ComputeError",
    "ExecutionNotAvailable",
    "InvalidBackendConfig",
    "InvalidRunSpec",
    "SshAuthFailed",
    "SshConnectionRefused",
    "SshDnsFailed",
    "SshError",
    "SshFailed",
    "SshHostKeyChanged",
    "SshHostKeyUnknown",
    "SshIdentityMissing",
    "SshNotInstalled",
    "SshProbeFailed",
    "SshTimeout",
    "SshUnreachable",
    "UnknownBackendKind",
]


class ComputeError(OrangeError):
    code = "compute.error"


class ExecutionNotAvailable(ComputeError):
    """Automatic execution (submit / status / logs / fetch / cancel) is planned, not built yet.

    ``details``: ``{backend, kind, operation, command}``; ``command`` is ``orange run import``.
    """

    code = "compute.execution_not_available"
    http_status = 501


class InvalidRunSpec(ValidationFailed):
    """A :class:`~orange_core.compute.spec.RunSpec` is not valid (``details.errors``)."""

    code = "compute.invalid_spec"


class InvalidBackendConfig(ValidationFailed):
    """A compute backend definition is not valid (``details.field`` / ``details.reason``)."""

    code = "compute.invalid_backend"


class BackendNotFound(NotFoundError):
    code = "compute.backend_not_found"


class BackendExists(ConflictError):
    code = "compute.backend_exists"


class BuiltinBackend(ValidationFailed):
    """``local`` (this computer) is built in: it cannot be added, changed or removed."""

    code = "compute.builtin_backend"


class UnknownBackendKind(ValidationFailed):
    """No built-in kind or installed plugin provides this backend kind (``details.known``)."""

    code = "compute.unknown_kind"


class BackendPluginFailed(ComputeError):
    """A compute-backend plugin could not be loaded or failed to build its backend."""

    code = "compute.plugin_failed"
    http_status = 500


# --- SSH check failures (each has its own hint in the catalogs) -------------------------------


class SshError(ComputeError):
    """Base of SSH connection-check failures (``details``: ``backend``, ``host``, ``stderr``)."""

    code = "compute.ssh_failed"


class SshFailed(SshError):
    """ssh failed for a reason Orange does not recognise (``details.stderr`` has the last lines)."""

    code = "compute.ssh_failed"


class SshNotInstalled(SshError):
    code = "compute.ssh_not_installed"


class SshHostKeyUnknown(SshError):
    """The server's host key is not in ``known_hosts`` (connect once with ``ssh user@host``)."""

    code = "compute.ssh_host_key_unknown"


class SshHostKeyChanged(SshError):
    """The server's host key differs from the one in ``known_hosts`` (possible attack, or a reinstall)."""

    code = "compute.ssh_host_key_changed"


class SshAuthFailed(SshError):
    code = "compute.ssh_auth_failed"


class SshTimeout(SshError):
    code = "compute.ssh_timeout"


class SshDnsFailed(SshError):
    code = "compute.ssh_dns_failed"


class SshConnectionRefused(SshError):
    code = "compute.ssh_connection_refused"


class SshUnreachable(SshError):
    code = "compute.ssh_unreachable"


class SshIdentityMissing(SshError):
    """``identity_file`` does not exist on this computer."""

    code = "compute.ssh_identity_missing"


class SshProbeFailed(SshError):
    """The connection worked but the server's answer to the probe could not be read."""

    code = "compute.ssh_probe_failed"
