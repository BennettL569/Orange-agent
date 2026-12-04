"""The dataset registry of a workspace (plan §5.10 "数据集登记", §5.1 ``data/``).

* :mod:`~orange_core.datasets.events` — slice ``datasets`` (``dataset.created`` / ``updated`` /
  ``rehashed`` / ``removed``; display ids ``D0001``);
* :mod:`~orange_core.datasets.service` — :class:`DatasetService` (import, register, edit, rehash, remove);
* :mod:`~orange_core.datasets.files` — scanning, copying and hashing data files without following links;
* :mod:`~orange_core.datasets.manifest` — ``data/MANIFEST.sha256`` (``sha256sum`` format) and its status;
* :mod:`~orange_core.datasets.datasheet` — the generated ``data/DATASHEET.md``.

See ``docs/dev/COMPUTE.md`` §11.
"""

from __future__ import annotations

from orange_core.datasets.errors import (
    DataImportSymlinkEscape,
    DataImportTooLarge,
    DataInvalid,
    DataPathInvalid,
    DatasetAlreadyRegistered,
    DatasetNotFound,
    DataStorageFailed,
)
from orange_core.datasets.files import DataImportLimits
from orange_core.datasets.manifest import check_files, compare_recorded, manifest_sha256, manifest_status
from orange_core.datasets.model import DATASET_PREFIX, Dataset, DatasetMeta, license_known
from orange_core.datasets.service import (
    DatasetService,
    ImportOutcome,
    normalize_dataset_id,
)

__all__ = [
    "DATASET_PREFIX",
    "DataImportLimits",
    "DataImportSymlinkEscape",
    "DataImportTooLarge",
    "DataInvalid",
    "DataPathInvalid",
    "DataStorageFailed",
    "Dataset",
    "DatasetAlreadyRegistered",
    "DatasetMeta",
    "DatasetNotFound",
    "DatasetService",
    "ImportOutcome",
    "check_files",
    "compare_recorded",
    "license_known",
    "manifest_sha256",
    "manifest_status",
    "normalize_dataset_id",
]
