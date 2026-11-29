"""Papers (plan §5.11). For now only the writing package export (plan M1a node 2):
:func:`build_writing_pack` / :func:`export_writing_pack` build a versioned bundle of research points,
verified references, linked evidence and the target's requirements for the M1b writing pipeline.
"""

from __future__ import annotations

from orange_core.papers.errors import (
    PackDestinationExists,
    PackDestinationInvalid,
    PackNoPoints,
    PackNotFound,
    PackTooManyPoints,
    PackWriteFailed,
)
from orange_core.papers.manifest import PACK_FORMAT, PACK_VERSION, PackManifest
from orange_core.papers.pack import (
    MAX_POINTS,
    PACKS_GITIGNORE_LINE,
    VERIFIED_STATUSES,
    PackWriteResult,
    WritingPack,
    build_writing_pack,
    default_pack_name,
    export_writing_pack,
    find_pack,
    packs_dir,
    resolve_destination,
    write_pack,
)
from orange_core.papers.render import warning_text

__all__ = [
    "MAX_POINTS",
    "PACKS_GITIGNORE_LINE",
    "PACK_FORMAT",
    "PACK_VERSION",
    "VERIFIED_STATUSES",
    "PackDestinationExists",
    "PackDestinationInvalid",
    "PackManifest",
    "PackNoPoints",
    "PackNotFound",
    "PackTooManyPoints",
    "PackWriteFailed",
    "PackWriteResult",
    "WritingPack",
    "build_writing_pack",
    "default_pack_name",
    "export_writing_pack",
    "find_pack",
    "packs_dir",
    "resolve_destination",
    "warning_text",
    "write_pack",
]
