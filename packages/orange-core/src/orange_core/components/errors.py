"""Optional-component errors (stable codes; messages in ``content/locales/<loc>/errors.components.json``).

Every placeholder of a message is a scalar in the error's ``details`` (``component`` everywhere)."""

from __future__ import annotations

from orange_core.errors import ConflictError, NotFoundError, OrangeError, ValidationFailed

__all__ = [
    "ComponentError",
    "ComponentInUse",
    "DiskSpaceLow",
    "DockerUnavailable",
    "GrobidFailed",
    "InstallCancelled",
    "InstallFailed",
    "InstallInterrupted",
    "InstallRunning",
    "LicenseNotAccepted",
    "ModelHashMismatch",
    "NotInstalled",
    "UnknownComponent",
    "UnknownLocalModel",
    "UnsupportedPlatform",
    "UvMissing",
    "WorkerFailed",
    "WorkerTimeout",
]


class ComponentError(OrangeError):
    code = "components.error"


class UnknownComponent(NotFoundError):
    """No built-in component has this id (``details``: ``component``, ``known``)."""

    code = "components.unknown"


class UnknownLocalModel(NotFoundError):
    """A ``local:`` model reference names no local component model (``details``: ``model``, ``known``)."""

    code = "components.unknown_model"


class NotInstalled(ComponentError):
    """The component is needed but not installed (``details``: ``component``, ``model?``)."""

    code = "components.not_installed"
    http_status = 409


class UnsupportedPlatform(ValidationFailed):
    """The component has no build for this computer (``details``: ``component``, ``platform``)."""

    code = "components.unsupported_platform"


class LicenseNotAccepted(ValidationFailed):
    """The component's licence needs an explicit acceptance (``details``: ``component``, ``license``,
    ``license_url``)."""

    code = "components.license_not_accepted"


class InstallRunning(ConflictError):
    """Another installation is running (``details``: ``component``, ``running``)."""

    code = "components.install_running"


class ComponentInUse(ConflictError):
    """The component cannot be removed now (``details``: ``component``, ``reason``)."""

    code = "components.in_use"


class UvMissing(ComponentError):
    """``uv`` (which builds the component environments) was not found (``details``: ``component``)."""

    code = "components.uv_missing"
    http_status = 424


class DockerUnavailable(ComponentError):
    """``docker`` is missing or its daemon does not answer (``details``: ``component``, ``reason``)."""

    code = "components.docker_unavailable"
    http_status = 424


class DiskSpaceLow(ComponentError):
    """Not enough free space for the download (``details``: ``component``, ``needed_mb``, ``free_mb``)."""

    code = "components.disk_space"
    http_status = 507


class InstallFailed(ComponentError):
    """An installation step failed (``details``: ``component``, ``step``, ``exit_code``, ``log``)."""

    code = "components.install_failed"
    http_status = 500


class InstallCancelled(ComponentError):
    """The installation was cancelled (``details``: ``component``, ``step``)."""

    code = "components.install_cancelled"


class InstallInterrupted(ComponentError):
    """An installation stopped without finishing (the server ended meanwhile; ``details``: ``component``,
    ``step``)."""

    code = "components.install_interrupted"


class ModelHashMismatch(ComponentError):
    """A downloaded model file has another SHA-256 than the pinned one (``details``: ``component``,
    ``file``, ``expected``, ``got``)."""

    code = "components.model_hash_mismatch"
    http_status = 502


class WorkerFailed(ComponentError):
    """The component's worker process failed (``details``: ``component``, ``reason``, ``log``)."""

    code = "components.worker_failed"
    http_status = 503


class WorkerTimeout(ComponentError):
    """The component's worker did not answer in time (``details``: ``component``, ``seconds``, ``log``)."""

    code = "components.worker_timeout"
    http_status = 504


class GrobidFailed(ComponentError):
    """The local GROBID service could not be started or answered with an error (``details``:
    ``component``, ``reason``)."""

    code = "components.grobid_failed"
    http_status = 502
