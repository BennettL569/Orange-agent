"""Optional components (plan §5.16, D8, D10; ``docs/dev/COMPONENTS.md``).

Local embedding / reranking models (Qwen3-Embedding-0.6B, Qwen3-Reranker-0.6B), the tier-1 PDF parser
(MinerU), GROBID and the TeX Live image are not part of Orange: the user installs them on demand
(``orange component install <id>``), each into its own folder under ``<ORANGE_HOME>/runtime/components/``
— the Python ones in their own uv environment, from hash-locked requirements, through the configured
mirrors. Nothing here downloads anything unless the user started an installation; at run time the
components work offline (and, where the OS allows it, in a no-network sandbox).

This package must not import ``orange_core.kb`` or ``orange_core.papers`` (import-linter): the knowledge
base uses it, not the other way round.
"""

from __future__ import annotations

from orange_core.components.definitions import (
    BUILTIN_COMPONENTS,
    LOCAL_PROVIDER_ID,
    current_platform,
    docker_reference,
    get_definitions,
)
from orange_core.components.errors import (
    ComponentError,
    DiskSpaceLow,
    DockerUnavailable,
    GrobidFailed,
    InstallCancelled,
    InstallFailed,
    InstallInterrupted,
    InstallRunning,
    LicenseNotAccepted,
    ModelHashMismatch,
    NotInstalled,
    UnknownComponent,
    UnknownLocalModel,
    UnsupportedPlatform,
    UvMissing,
    WorkerFailed,
    WorkerTimeout,
)
from orange_core.components.grobid import GrobidService, pdf_metadata_source
from orange_core.components.local_models import (
    LOCAL_MODELS,
    LocalEmbedder,
    LocalReranker,
    is_local_ref,
    local_embedder,
    local_model,
    local_model_entries,
    local_reranker,
)
from orange_core.components.manager import ComponentManager, default_manager, set_default_manager
from orange_core.components.model import ComponentSpec, ComponentView, InstallRecord
from orange_core.components.pdf import (
    BibAuthor,
    BibHeader,
    BibReference,
    PdfMetadataSource,
    Tier1Parser,
    Tier1Result,
    tier1_pdf_parser,
)
from orange_core.components.worker import shutdown_all

__all__ = [
    "BUILTIN_COMPONENTS",
    "LOCAL_MODELS",
    "LOCAL_PROVIDER_ID",
    "BibAuthor",
    "BibHeader",
    "BibReference",
    "ComponentError",
    "ComponentManager",
    "ComponentSpec",
    "ComponentView",
    "DiskSpaceLow",
    "DockerUnavailable",
    "GrobidFailed",
    "GrobidService",
    "InstallCancelled",
    "InstallFailed",
    "InstallInterrupted",
    "InstallRecord",
    "InstallRunning",
    "LicenseNotAccepted",
    "LocalEmbedder",
    "LocalReranker",
    "ModelHashMismatch",
    "NotInstalled",
    "PdfMetadataSource",
    "Tier1Parser",
    "Tier1Result",
    "UnknownComponent",
    "UnknownLocalModel",
    "UnsupportedPlatform",
    "UvMissing",
    "WorkerFailed",
    "WorkerTimeout",
    "current_platform",
    "default_manager",
    "docker_reference",
    "get_definitions",
    "is_local_ref",
    "local_embedder",
    "local_model",
    "local_model_entries",
    "local_reranker",
    "pdf_metadata_source",
    "set_default_manager",
    "shutdown_all",
    "tier1_pdf_parser",
]
