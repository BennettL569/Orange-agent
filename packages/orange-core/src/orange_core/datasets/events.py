"""Projection slice ``datasets`` (the dataset registry), ARCHITECTURE.md §4.

Event types owned here (``subject`` is the display id)::

    dataset.created   subject=D0001  data={display_id, slug, name, kind, path, source, license, version,
                                          description, citation, files, bytes, sha256, imported,
                                          original_name}
    dataset.updated   subject=D0001  data={changed: {name?, source?, license?, version?, description?,
                                          citation?}}
    dataset.rehashed  subject=D0001  data={sha256, files, bytes, previous}
    dataset.removed   subject=D0001  data={path}   (unregistered; the files stay)

``dataset.created`` is a ``*.created`` event, so the foundation ``counters`` slice allocates ``D`` ids
(a removed dataset's id is never handed out again). Reducers are tolerant (unknown datasets, a second
``created`` for the same id are ignored) and replace published models instead of mutating them.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from orange_core.datasets.model import Dataset
from orange_core.events import EntityRow, Event, register_slice

__all__ = [
    "DATASET_CREATED",
    "DATASET_REHASHED",
    "DATASET_REMOVED",
    "DATASET_UPDATED",
    "EDITABLE_FIELDS",
    "EVENT_TYPES",
    "SLICE_NAME",
    "DatasetsState",
]

SLICE_NAME = "datasets"
DATASET_CREATED = "dataset.created"
DATASET_UPDATED = "dataset.updated"
DATASET_REHASHED = "dataset.rehashed"
DATASET_REMOVED = "dataset.removed"
EVENT_TYPES = (DATASET_CREATED, DATASET_UPDATED, DATASET_REHASHED, DATASET_REMOVED)

#: Fields ``dataset.updated`` may change.
EDITABLE_FIELDS = ("name", "source", "license", "version", "description", "citation")


@dataclass
class DatasetsState:
    """State of the ``datasets`` slice (read it through :class:`~orange_core.datasets.DatasetService`)."""

    datasets: dict[str, Dataset] = field(default_factory=dict)


def _str(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _int(value: Any) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _on_created(state: DatasetsState, event: Event) -> None:
    data = event.data
    did = _str(data.get("display_id")) or _str(event.subject)
    path = _str(data.get("path"))
    if not did or did in state.datasets or not path:
        return
    kind = data.get("kind") if data.get("kind") in ("raw", "processed") else "raw"
    try:
        dataset = Dataset(
            id=did,
            name=_str(data.get("name")) or did,
            slug=_str(data.get("slug")),
            kind=kind,
            path=path,
            source=_str(data.get("source")),
            license=_str(data.get("license")),
            version=_str(data.get("version")),
            description=_str(data.get("description")),
            citation=_str(data.get("citation")),
            files=_int(data.get("files")),
            bytes=_int(data.get("bytes")),
            sha256=_str(data.get("sha256")),
            imported=data.get("imported") is True,
            original_name=_str(data.get("original_name")) or None,
            created_at=event.ts,
            updated_at=event.ts,
            updated_seq=event.seq,
        )
    except ValueError:
        return
    state.datasets[did] = dataset


def _on_updated(state: DatasetsState, event: Event) -> None:
    current = state.datasets.get(_str(event.subject))
    changed = event.data.get("changed")
    if current is None or not isinstance(changed, dict):
        return
    update = {k: v for k, v in changed.items() if k in EDITABLE_FIELDS and isinstance(v, str)}
    if update.get("name") == "":
        update.pop("name")
    state.datasets[current.id] = current.model_copy(
        update={**update, "updated_at": event.ts, "revision": current.revision + 1, "updated_seq": event.seq}
    )


def _on_rehashed(state: DatasetsState, event: Event) -> None:
    current = state.datasets.get(_str(event.subject))
    sha = _str(event.data.get("sha256"))
    if current is None or not sha:
        return
    state.datasets[current.id] = current.model_copy(
        update={
            "sha256": sha,
            "files": _int(event.data.get("files")),
            "bytes": _int(event.data.get("bytes")),
            "updated_at": event.ts,
            "revision": current.revision + 1,
            "updated_seq": event.seq,
        }
    )


def _on_removed(state: DatasetsState, event: Event) -> None:
    state.datasets.pop(_str(event.subject), None)


def _rows(state: DatasetsState) -> Iterator[EntityRow]:
    for ds in tuple(state.datasets.values()):
        yield EntityRow(
            kind="dataset",
            id=ds.id,
            status=ds.kind,
            revision=ds.revision,
            data={"name": ds.name, "path": ds.path, "license": ds.license, "version": ds.version,
                  "sha256": ds.sha256},
            updated_seq=ds.updated_seq,
        )  # fmt: skip


register_slice(
    SLICE_NAME,
    initial=DatasetsState,
    reducers={
        DATASET_CREATED: _on_created,
        DATASET_UPDATED: _on_updated,
        DATASET_REHASHED: _on_rehashed,
        DATASET_REMOVED: _on_removed,
    },
    entity_rows=_rows,
)

from orange_core.datasets.event_payloads import register_payloads as _register_payloads  # noqa: E402

_register_payloads()
