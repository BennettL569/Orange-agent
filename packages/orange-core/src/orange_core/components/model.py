"""Data models of optional components: pinned definitions, install records, API views.

* :class:`ComponentSpec` — a built-in, pinned definition (:mod:`orange_core.components.definitions`).
* :class:`InstallRecord` — ``<components>/<id>/component.json``, written last by a successful
  installation (the commit point; its JSON Schema is exported to ``schemas/components/``).
* :class:`InstallState` — ``<components>/<id>/install-state.json`` while installing and after a failure.
* :class:`ComponentView` — what ``GET /components`` and ``orange component status`` show.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "INSTALL_RECORD_VERSION",
    "Capability",
    "ComponentSpec",
    "ComponentState",
    "ComponentView",
    "DockerImage",
    "ErrorInfo",
    "HubRef",
    "InstallProgress",
    "InstallRecord",
    "InstallState",
    "InstalledImage",
    "InstalledModel",
    "Isolation",
    "Kind",
    "LicenseAcceptance",
    "ModelArtifact",
    "ModelFile",
]

INSTALL_RECORD_VERSION = 1

Kind = Literal["uv", "docker"]
Capability = Literal["embedder", "reranker", "pdf_parser", "pdf_metadata", "tex"]
ComponentState = Literal["not_installed", "installing", "installed", "outdated", "failed", "unavailable"]
Isolation = Literal["sandbox", "env_only"]


class HubRef(BaseModel):
    """A model repository at a fixed revision (a commit id, never a branch)."""

    model_config = ConfigDict(frozen=True)

    repo: str
    revision: str


class ModelArtifact(BaseModel):
    """Model weights a uv component downloads from Hugging Face or ModelScope at install time."""

    model_config = ConfigDict(frozen=True)

    name: str
    """Folder under ``<component>/models/``."""
    huggingface: HubRef | None = None
    modelscope: HubRef | None = None
    verify_sha256: dict[str, str] = Field(default_factory=dict)
    """Every file of the model (relative to the model folder) with its SHA-256: only these files are
    downloaded, and after the download each must match and no other file may be there (hidden download
    bookkeeping such as ``.cache/`` aside), whichever hub or mirror served them."""
    license: str


class DockerImage(BaseModel):
    """A Docker image component."""

    model_config = ConfigDict(frozen=True)

    image: str
    """``repository:tag``."""
    digest: str | None = None
    """``sha256:…`` manifest(-list) digest the pull is pinned to (``None``: the tag only)."""
    port: int | None = None
    """Container port of a service image (GROBID: 8070)."""
    env_override: str | None = None
    """Environment variable that replaces :attr:`image` (``ORANGE_TEX_DOCKER_IMAGE``)."""


class ComponentSpec(BaseModel):
    """A pinned, built-in optional component (plan §5.16)."""

    model_config = ConfigDict(frozen=True)

    id: str
    kind: Kind
    provides: tuple[Capability, ...]
    version: str
    """Version shown to the user (the main package / image tag)."""
    license: str
    """SPDX expression or ``LicenseRef-…``."""
    license_url: str
    license_review: bool = False
    """True: the user must accept the licence explicitly before the download (not plain permissive)."""
    homepage: str
    approx_download_mb: int
    """Rough size of what an installation downloads (environment + models, or the image)."""
    platforms: tuple[str, ...]
    """``<sys.platform>-<machine>`` values with builds (``darwin-arm64``, ``linux-x86_64`` …)."""
    # --- uv components
    python: str | None = None
    requirements: tuple[str, ...] = ()
    """Top-level exact pins (``name==version``); the full set with hashes is :attr:`lock`."""
    exclude_newer: str | None = None
    """Resolution cutoff of :attr:`lock` (the 7-day rule of ``[tool.uv] exclude-newer``)."""
    lock: str | None = None
    """File name under ``content/components/locks/`` (``uv pip compile --universal --generate-hashes``)."""
    runner_args: tuple[str, ...] = ()
    """Arguments of the component runner (``--task embed`` …)."""
    models: tuple[ModelArtifact, ...] = ()
    model_download: Literal["hub", "mineru"] | None = None
    """How models are fetched: ``hub`` = :attr:`models` through the runner's ``download`` mode;
    ``mineru`` = MinerU's own ``mineru-kit models download --tier basic``."""
    model_ids: tuple[str, ...] = ()
    """``local:…`` model references this component serves (the ``local`` provider)."""
    dimensions: int | None = None
    """Vector size of an embedding component (checked by the install self-test)."""
    # --- docker components
    docker: DockerImage | None = None


class ErrorInfo(BaseModel):
    code: str
    message: str = ""
    details: dict[str, Any] = Field(default_factory=dict)


class InstallProgress(BaseModel):
    step: str
    index: int
    """0-based index of :attr:`step`."""
    total: int
    started_at: str | None = None


class ModelFile(BaseModel):
    size: int
    sha256: str | None = None


class InstalledModel(BaseModel):
    name: str
    source: Literal["huggingface", "modelscope", "mineru"]
    revision: str | None = None
    files: dict[str, ModelFile] = Field(default_factory=dict)


class InstalledImage(BaseModel):
    image: str
    digest: str | None = None
    id: str | None = None


class LicenseAcceptance(BaseModel):
    license: str
    at: str


class InstallRecord(BaseModel):
    """``component.json``: what an installation put on disk (written last, atomically)."""

    model_config = ConfigDict(extra="ignore")

    schema_version: int = INSTALL_RECORD_VERSION
    id: str
    kind: Kind
    version: str
    fingerprint: str
    """sha256 over the pinned definition (:func:`orange_core.components.locks.fingerprint`); another
    value than the current definition's means ``outdated``."""
    installed_at: str
    orange_version: str
    python: str | None = None
    uv_version: str | None = None
    lock_sha256: str | None = None
    packages: dict[str, str] = Field(default_factory=dict)
    models: list[InstalledModel] = Field(default_factory=list)
    docker: InstalledImage | None = None
    mirrors: dict[str, str] = Field(default_factory=dict)
    """Mirror settings used for the downloads (never credentials)."""
    license_accepted: LicenseAcceptance | None = None


class InstallState(BaseModel):
    """``install-state.json``: an installation in progress, or the last one that failed."""

    model_config = ConfigDict(extra="ignore")

    state: Literal["installing", "failed"]
    step: str | None = None
    started_at: str
    updated_at: str
    pid: int | None = None
    error: ErrorInfo | None = None


class ComponentView(BaseModel):
    """One component as the API and the CLI show it."""

    id: str
    kind: Kind
    provides: list[str]
    version: str
    state: ComponentState
    license: str
    license_url: str
    license_review: bool
    homepage: str
    approx_download_mb: int
    model_ids: list[str] = Field(default_factory=list)
    requirements: list[str] = Field(default_factory=list)
    image: str | None = None
    download_sources: dict[str, str] = Field(default_factory=dict)
    """Where an installation downloads from now (``python``, ``packages``, ``models``, ``image``): the
    configured mirrors, else the upstream hosts."""
    path: str
    installed_at: str | None = None
    installed_version: str | None = None
    disk_bytes: int | None = None
    isolation: Isolation | None = None
    """How a worker of this component is kept off the network at run time (uv components)."""
    unavailable_reason: str | None = None
    """``platform`` / ``docker`` when :attr:`state` is ``unavailable``."""
    progress: InstallProgress | None = None
    error: ErrorInfo | None = None
    log_path: str | None = None
    log_tail: list[str] = Field(default_factory=list)
    record: InstallRecord | None = None
