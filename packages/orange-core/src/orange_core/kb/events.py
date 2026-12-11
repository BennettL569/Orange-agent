"""Projection slice ``kb`` (ARCHITECTURE.md §4: ``kb.*`` events are owned by the knowledge base).

Event types (written by :class:`~orange_core.kb.service.KnowledgeBase` when it has a workspace)::

    kb.pack_added   subject=<pack id>  data={pack_id, layer, name, version, path, content_sha256,
                                             license, source, replaced: bool}
    kb.files_added  subject=<layer>    data={layer, files: [relpath, ...], count}
    kb.indexed      subject=<layer>    data={layer, added, updated, removed, unchanged, failed,
                                             docs, chunks, rebuilt: bool, rebuild_reasons: [str],
                                             fts_backend, embedder_model_id: str | None,
                                             vectors_added, vectors_pending}

``vectors_added`` counts files indexed earlier without vectors (the embedding model had failed) whose
vectors this refresh added; ``vectors_pending`` the files still found by keywords only.

``path`` / ``files`` are relative to the layer root (``<workspace>/knowledge`` or
``~/.orange/knowledge``); counts are integers. ``kb.indexed`` is only written when an index
actually changed. Reducers are tolerant of missing fields.

State (``ws.state.kb``): :class:`KbState` — installed packs keyed ``"<layer>/<pack id>"``, the last
``kb.indexed`` summary per layer and the number of loose files added per layer. Packs are mirrored
to ``state.db`` as entity rows of kind ``kb_pack``.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from orange_core.events import EntityRow, Event, register_slice

__all__ = [
    "EVENT_TYPES",
    "KB_FILES_ADDED",
    "KB_INDEXED",
    "KB_PACK_ADDED",
    "SLICE_NAME",
    "KbPackRecord",
    "KbState",
]

SLICE_NAME = "kb"
KB_PACK_ADDED = "kb.pack_added"
KB_FILES_ADDED = "kb.files_added"
KB_INDEXED = "kb.indexed"
EVENT_TYPES = (KB_PACK_ADDED, KB_FILES_ADDED, KB_INDEXED)


@dataclass
class KbPackRecord:
    pack_id: str
    layer: str
    name: str = ""
    version: str = ""
    path: str = ""
    content_sha256: str | None = None
    license: str = ""
    source: str = ""
    added_seq: int = 0
    added_at: str = ""
    revision: int = 0
    """+1 per ``kb.pack_added`` for the same layer/pack (re-installs, upgrades)."""


@dataclass
class KbState:
    packs: dict[str, KbPackRecord] = field(default_factory=dict)
    indexed: dict[str, dict[str, Any]] = field(default_factory=dict)
    """Last ``kb.indexed`` data per layer, plus ``seq`` and ``ts``."""
    files_added: dict[str, int] = field(default_factory=dict)
    index_runs: int = 0


def _str(value: Any, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _on_pack_added(state: KbState, event: Event) -> None:
    data = event.data
    pack_id = _str(data.get("pack_id")) or _str(event.subject)
    if not pack_id:
        return
    layer = _str(data.get("layer"), "project")
    key = f"{layer}/{pack_id}"
    previous = state.packs.get(key)
    state.packs[key] = KbPackRecord(
        pack_id=pack_id,
        layer=layer,
        name=_str(data.get("name")),
        version=_str(data.get("version")),
        path=_str(data.get("path")),
        content_sha256=data.get("content_sha256") if isinstance(data.get("content_sha256"), str) else None,
        license=_str(data.get("license")),
        source=_str(data.get("source")),
        added_seq=event.seq,
        added_at=event.ts.isoformat(),
        revision=(previous.revision if previous else 0) + 1,
    )


def _on_files_added(state: KbState, event: Event) -> None:
    layer = _str(event.data.get("layer")) or _str(event.subject, "project")
    count = event.data.get("count")
    if not isinstance(count, int):
        files = event.data.get("files")
        count = len(files) if isinstance(files, list) else 0
    state.files_added[layer] = state.files_added.get(layer, 0) + count


def _on_indexed(state: KbState, event: Event) -> None:
    layer = _str(event.data.get("layer")) or _str(event.subject)
    if not layer:
        return
    state.index_runs += 1
    state.indexed[layer] = {**event.data, "seq": event.seq, "ts": event.ts.isoformat()}


def _rows(state: KbState) -> Iterator[EntityRow]:
    for key, pack in sorted(state.packs.items()):
        yield EntityRow(
            kind="kb_pack",
            id=key,
            status="installed",
            revision=pack.revision,
            data={
                "pack_id": pack.pack_id,
                "layer": pack.layer,
                "name": pack.name,
                "version": pack.version,
                "path": pack.path,
                "content_sha256": pack.content_sha256,
                "license": pack.license,
            },
            updated_seq=pack.added_seq,
        )


register_slice(
    SLICE_NAME,
    initial=KbState,
    reducers={KB_PACK_ADDED: _on_pack_added, KB_FILES_ADDED: _on_files_added, KB_INDEXED: _on_indexed},
    entity_rows=_rows,
)

from orange_core.kb.event_payloads import register_payloads as _register_payloads  # noqa: E402

_register_payloads()
