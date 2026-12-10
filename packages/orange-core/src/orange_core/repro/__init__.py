"""Reproduction packages for a paper or for chosen runs (plan §5.10 "导出复现包").

See :mod:`orange_core.repro.package` and ``docs/dev/COMPUTE.md`` §12. ``orange_core.papers`` never imports
this package.
"""

from __future__ import annotations

from orange_core.repro.errors import (
    ReproDestinationExists,
    ReproDestinationInvalid,
    ReproNotFound,
    ReproNothingToExport,
    ReproWriteFailed,
)
from orange_core.repro.model import REPRO_VERSION, ReproManifest
from orange_core.repro.package import (
    ReproPackage,
    build_repro,
    default_repro_name,
    export_repro,
    find_repro,
    repro_dir,
)

__all__ = [
    "REPRO_VERSION",
    "ReproDestinationExists",
    "ReproDestinationInvalid",
    "ReproManifest",
    "ReproNotFound",
    "ReproNothingToExport",
    "ReproPackage",
    "ReproWriteFailed",
    "build_repro",
    "default_repro_name",
    "export_repro",
    "find_repro",
    "repro_dir",
]
