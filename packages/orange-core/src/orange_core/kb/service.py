"""The knowledge base: layered sources, incremental indexing and cross-layer search (plan §5.8, §D8).

Layers (nearest first) and their source folders:

* ``project`` (L3) — ``<workspace>/knowledge`` (only when the knowledge base has a workspace)
* ``user`` (L2)    — ``~/.orange/knowledge``
* ``builtin`` (L0) — ``content/kb`` shipped with Orange (none in build v0.1; read-only)

A layer folder holds *knowledge packs* (any folder containing ``kbpack.toml``; a file belongs to the
nearest enclosing pack) and loose Markdown / text / PDF files. Hidden files and folders are ignored.

* :meth:`KnowledgeBase.add_pack` / :meth:`KnowledgeBase.add_files` copy sources into the user or
  project layer (they do not index; call :meth:`KnowledgeBase.refresh`).
* :meth:`KnowledgeBase.refresh` re-indexes incrementally by content hash (one
  :class:`~orange_core.kb.retriever.LanceRetriever` per layer) and rebuilds a layer when its index was
  built with another embedder / chunker.
* :meth:`KnowledgeBase.search` queries every layer and merges the rank-based scores, multiplying them by
  :data:`LAYER_BOOST` so the nearest layer wins close calls; identical passages found in several
  layers are returned once (nearest copy).

With a workspace, mutations are recorded as ``kb.*`` events (:mod:`orange_core.kb.events`) and
``.orange/kb.lock.json`` (:mod:`orange_core.kb.lock`) is kept up to date. A read-only workspace
(newer schema) refuses project-layer writes and gets neither events nor lock updates.

The lock's ``embedder`` describes the **index**, not the caller: it is read from the project index
metadata (else carried over from the previous lock), so a knowledge base opened without an embedder
never rewrites it to ``null``. Problems that do not stop an operation (invalid manifests, oversized
or unreadable files, an index whose embedder is not configured, a lock that cannot be written) are
returned as :class:`~orange_core.kb.model.KbProblem` with stable, localizable codes; a failure to
write the lock never fails a refresh whose index update already succeeded.

Builtin (L0) integrity: when ``content/kb/SHA256SUMS.json`` (``{"files": {relpath: sha256}}``) is
present, every indexed builtin file is checked against it (problems ``builtin_tampered`` /
``builtin_unverified``); see :func:`write_builtin_kb_manifest`.

Refresh and search never block the event loop: scanning, hashing, LanceDB writes / queries and the
lock run in worker threads.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import shutil
import tempfile
import time
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

from orange_core.errors import OrangeError, PermissionDenied, ReadOnlyWorkspace
from orange_core.events import Actor, NewEvent
from orange_core.kb.errors import (
    KbEmbedderMissing,
    KbFileExists,
    KbNoWorkspace,
    KbPackExists,
    KbPackInvalid,
    KbUnsupportedFile,
)
from orange_core.kb.events import KB_FILES_ADDED, KB_INDEXED, KB_PACK_ADDED
from orange_core.kb.files import (
    atomic_write_text,
    install_tree,
    is_ignored,
    iter_tree,
    sha256_file,
    tree_hash,
)
from orange_core.kb.ingest import ChunkingOptions, media_type_for
from orange_core.kb.lock import (
    KbLock,
    LockedEmbedder,
    LockedIndex,
    LockedPack,
    LockedSkill,
    read_kb_lock,
    write_kb_lock,
)
from orange_core.kb.model import (
    BUILTIN_MANIFEST_FILE,
    KB_LAYERS_NEAREST_FIRST,
    MANIFEST_FILE,
    Hit,
    KbLayer,
    KbProblem,
    KbProblemCode,
    KbScope,
    PackInfo,
    load_manifest,
)
from orange_core.kb.retriever import (
    FtsBackend,
    IndexStatus,
    LanceRetriever,
    SearchFilters,
    SourceFile,
    SyncReport,
)
from orange_core.paths import home_paths
from orange_core.runtime_api import Embedder

if TYPE_CHECKING:
    from orange_core.workspace import Workspace

__all__ = [
    "LAYER_BOOST",
    "MAX_SOURCE_BYTES",
    "KnowledgeBase",
    "RefreshReport",
    "builtin_kb_root",
    "read_builtin_kb_manifest",
    "write_builtin_kb_manifest",
]

log = logging.getLogger(__name__)

#: Multiplier applied to each layer's RRF scores when layers are merged (nearest layer boosted).
#: With RRF's k=60, a project hit at rank ≤ 3 outranks a user hit at rank 1.
LAYER_BOOST: dict[KbLayer, float] = {KbLayer.PROJECT: 1.10, KbLayer.USER: 1.05, KbLayer.BUILTIN: 1.0}
#: Source files larger than this are not indexed (reported as a problem).
MAX_SOURCE_BYTES = 256 * 1024 * 1024
_RACY_SECONDS = 3.0


def builtin_kb_root() -> Path | None:
    """``content/kb`` (L0 knowledge packs), ``None`` when Orange's content directory is missing."""
    from orange_core.resources import ContentMissing, content_root

    try:
        return content_root() / "kb"
    except ContentMissing:
        return None


def read_builtin_kb_manifest(root: Path) -> dict[str, str] | None:
    """``{relpath: sha256}`` from ``<root>/SHA256SUMS.json`` (``None`` if missing or malformed)."""
    path = root / BUILTIN_MANIFEST_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        log.warning("ignoring unreadable builtin knowledge manifest %s: %s", path, exc)
        return None
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, dict):
        return None
    return {str(k): str(v) for k, v in files.items()}


def write_builtin_kb_manifest(root: Path) -> Path:
    """Write ``<root>/SHA256SUMS.json`` for every indexable file below ``root`` (release tooling)."""
    files = {rel: sha256_file(path) for rel, path in iter_tree(root) if media_type_for(path) is not None}
    path = root / BUILTIN_MANIFEST_FILE
    data = {"files": dict(sorted(files.items())), "schema_version": 1}
    atomic_write_text(path, json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    return path


class RefreshReport(BaseModel):
    """Result of :meth:`KnowledgeBase.refresh`."""

    layers: list[SyncReport] = Field(default_factory=list)
    problems: list[KbProblem] = Field(default_factory=list)
    """Non-fatal problems (invalid ``kbpack.toml``, oversized / unreadable files, a layer skipped
    because its embedder is not configured, builtin integrity, the lock); per-file ingestion
    failures are in each layer's :attr:`SyncReport.failed`, PDFs indexed with text that could not be
    decoded in :attr:`SyncReport.partly_unreadable`."""
    lock_written: bool = False

    @property
    def changed(self) -> bool:
        return any(r.changed for r in self.layers)

    def totals(self) -> dict[str, int]:
        return {
            "added": sum(len(r.added) for r in self.layers),
            "updated": sum(len(r.updated) for r in self.layers),
            "removed": sum(len(r.removed) for r in self.layers),
            "failed": sum(len(r.failed) for r in self.layers),
            "docs": sum(r.docs for r in self.layers),
            "chunks": sum(r.chunks for r in self.layers),
        }

    def summary(self, locale: str | None = None) -> str:
        """Localized one-line summary (``kb.refresh.summary``)."""
        from orange_core.i18n import t

        return t("kb.refresh.summary", locale, **self.totals())

    def all_problems(self) -> list[KbProblem]:
        """Scan problems followed by every layer's per-file failures, then the files indexed with part of
        their text missing (``partly_unreadable``)."""
        return [
            *self.problems,
            *(p for r in self.layers for p in r.failed.values()),
            *(p for r in self.layers for p in r.partly_unreadable.values()),
        ]

    def localized_problems(self, locale: str | None = None) -> list[str]:
        """User-facing texts of :meth:`all_problems` (``kb.problem.<code>``)."""
        return [p.localized(locale) for p in self.all_problems()]


class _LayerScan(BaseModel):
    sources: list[SourceFile] = Field(default_factory=list)
    packs: list[PackInfo] = Field(default_factory=list)
    problems: list[KbProblem] = Field(default_factory=list)


class KnowledgeBase:
    """Layered knowledge base for one workspace (or none: user + builtin layers only).

    ``embedder`` (an :class:`~orange_core.runtime_api.Embedder`) enables hybrid BM25 + vector search;
    its ``model_id`` is stored with every index and in ``kb.lock.json``. ``fts_backend`` and
    ``chunking`` are passed to each layer's :class:`~orange_core.kb.retriever.LanceRetriever`.
    ``builtin_root`` overrides ``content/kb`` (tests). ``actor`` is recorded on events.
    """

    def __init__(
        self,
        workspace: Workspace | None = None,
        *,
        embedder: Embedder | None = None,
        fts_backend: FtsBackend = "auto",
        chunking: ChunkingOptions | None = None,
        builtin_root: Path | None = None,
        actor: Actor | None = None,
    ) -> None:
        self.workspace = workspace
        self.embedder = embedder
        self.fts_backend: FtsBackend = fts_backend
        self.chunking = chunking or ChunkingOptions()
        self._builtin_root = builtin_root
        self.actor = actor or Actor.system("kb")
        self._retrievers: dict[KbLayer, LanceRetriever] = {}
        self._hash_cache: dict[tuple[str, int, int], str] = {}

    def __repr__(self) -> str:
        ws = self.workspace.root if self.workspace is not None else None
        return f"<KnowledgeBase workspace={ws} embedder={self.embedder.model_id if self.embedder else None}>"

    # --- layout -------------------------------------------------------------------------------
    def layers(self) -> list[KbLayer]:
        """Layers available to this knowledge base, nearest first."""
        return [layer for layer in KB_LAYERS_NEAREST_FIRST if self.layer_root(layer) is not None]

    def layer_root(self, layer: KbLayer | str) -> Path | None:
        """Source folder of ``layer`` (may not exist yet); ``None`` when the layer is unavailable."""
        layer = KbLayer(layer)
        if layer is KbLayer.PROJECT:
            return self.workspace.paths.knowledge if self.workspace is not None else None
        if layer is KbLayer.USER:
            return home_paths().knowledge
        return self._builtin_root if self._builtin_root is not None else builtin_kb_root()

    def index_dir(self, layer: KbLayer | str) -> Path:
        """LanceDB directory holding ``layer``'s table (project: workspace cache; others: Orange home)."""
        layer = KbLayer(layer)
        if layer is KbLayer.PROJECT:
            if self.workspace is None:
                raise KbNoWorkspace("the project layer needs a workspace")
            return self.workspace.paths.index / "kb"
        return home_paths().cache / "index" / "kb"

    def retriever(self, layer: KbLayer | str) -> LanceRetriever:
        """The (cached) per-layer retriever."""
        layer = KbLayer(layer)
        retriever = self._retrievers.get(layer)
        if retriever is None:
            root = self.layer_root(layer)
            if root is None:
                raise KbNoWorkspace(
                    f"the {layer.value} layer is not available", details={"layer": layer.value}
                )
            retriever = LanceRetriever(
                self.index_dir(layer),
                layer,
                root,
                embedder=self.embedder,
                fts_backend=self.fts_backend,
                chunking=self.chunking,
            )
            self._retrievers[layer] = retriever
        return retriever

    def _writable_root(self, scope: KbScope | str) -> tuple[KbLayer, Path]:
        layer = KbScope(scope).layer
        root = self.layer_root(layer)
        if root is None:
            raise KbNoWorkspace("the project layer needs a workspace", details={"scope": str(scope)})
        if layer is KbLayer.PROJECT and self.workspace is not None and self.workspace.read_only:
            raise ReadOnlyWorkspace("this workspace is read-only (written by a newer Orange)")
        return layer, root

    # --- hashing ------------------------------------------------------------------------------
    def _file_sha(self, path: Path) -> str:
        """SHA-256 of a file, memoised by (path, size, mtime). Files modified in the last
        :data:`_RACY_SECONDS` are always re-hashed: on file systems with coarse timestamps a second
        edit within the same tick would otherwise go unnoticed (the "racy git" problem)."""
        st = path.stat()
        key = (str(path), st.st_size, st.st_mtime_ns)
        cached = self._hash_cache.get(key)
        if cached is None:
            cached = sha256_file(path)
            # Compared with the file system's own clock, not orange_core.clock (tests freeze that).
            if time.time() - st.st_mtime > _RACY_SECONDS:
                self._hash_cache[key] = cached
        return cached

    def _pack_hash(self, pack_dir: Path) -> str:
        return tree_hash(pack_dir, file_hash=self._file_sha)

    def _pack_hash_or_none(self, pack: PackInfo, problems: list[KbProblem] | None = None) -> str | None:
        try:
            return self._pack_hash(pack.path)
        except OSError as exc:
            log.warning("cannot hash knowledge pack %s: %s", pack.path, exc)
            if problems is not None:
                problems.append(
                    KbProblem(
                        code=KbProblemCode.UNREADABLE,
                        layer=pack.layer,
                        path=pack.relpath,
                        message=f"cannot read every file of the pack: {exc}",
                    )
                )
            return None

    # --- scanning -----------------------------------------------------------------------------
    def _packs_in(
        self, layer: KbLayer, entries: list[tuple[str, Path]], problems: list[KbProblem] | None
    ) -> dict[str, PackInfo]:
        """Valid packs among ``entries`` keyed by their folder relpath; files are counted per pack."""
        packs: dict[str, PackInfo] = {}
        for rel, path in entries:
            if path.name != MANIFEST_FILE:
                continue
            try:
                manifest = load_manifest(path)
            except KbPackInvalid as exc:
                log.warning("ignoring invalid knowledge pack: %s", exc.message)
                if problems is not None:
                    problems.append(
                        KbProblem(code=KbProblemCode.PACK_INVALID, layer=layer, path=rel, message=exc.message)
                    )
                continue
            pack_rel = rel.rpartition("/")[0]
            packs[pack_rel] = PackInfo(manifest=manifest, layer=layer, path=path.parent, relpath=pack_rel)
        for rel, path in entries:
            if media_type_for(path) is not None:
                pack = _enclosing_pack(rel, packs)
                if pack is not None:
                    pack.files += 1
        return packs

    def _scan(self, layer: KbLayer) -> _LayerScan:
        scan = _LayerScan()
        root = self.layer_root(layer)
        if root is None or not root.is_dir():
            return scan
        entries = list(iter_tree(root))
        packs = self._packs_in(layer, entries, scan.problems)
        manifest = read_builtin_kb_manifest(root) if layer is KbLayer.BUILTIN else None
        for rel, path in entries:
            if media_type_for(path) is None:
                continue
            pack = _enclosing_pack(rel, packs)
            try:
                size = path.stat().st_size
                if size > MAX_SOURCE_BYTES:
                    scan.problems.append(
                        KbProblem(
                            code=KbProblemCode.TOO_LARGE,
                            layer=layer,
                            path=rel,
                            args={"max_bytes": MAX_SOURCE_BYTES},
                            message=f"file is larger than {MAX_SOURCE_BYTES} bytes",
                        )
                    )
                    continue
                sha = self._file_sha(path)
            except OSError as exc:
                scan.problems.append(
                    KbProblem(
                        code=KbProblemCode.UNREADABLE,
                        layer=layer,
                        path=rel,
                        args={"reason": "io_error"},
                        message=str(exc),
                    )
                )
                continue
            if layer is KbLayer.BUILTIN:
                self._check_builtin(rel, sha, manifest, scan.problems)
            scan.sources.append(
                SourceFile(relpath=rel, path=path, content_sha256=sha, pack_id=pack.id if pack else None)
            )
        scan.packs = sorted(packs.values(), key=lambda p: p.relpath)
        return scan

    @staticmethod
    def _check_builtin(
        rel: str, sha: str, manifest: dict[str, str] | None, problems: list[KbProblem]
    ) -> None:
        """Plan §5.8: L0 content is verified with SHA-256 (indexed anyway, reported when it fails)."""
        expected = manifest.get(rel) if manifest is not None else None
        if expected is None:
            problems.append(
                KbProblem(
                    code=KbProblemCode.BUILTIN_UNVERIFIED,
                    layer=KbLayer.BUILTIN,
                    path=rel,
                    message="not covered by SHA256SUMS.json",
                )
            )
        elif expected != sha:
            problems.append(
                KbProblem(
                    code=KbProblemCode.BUILTIN_TAMPERED,
                    layer=KbLayer.BUILTIN,
                    path=rel,
                    message="differs from SHA256SUMS.json",
                )
            )

    def list_packs(self, *, with_hash: bool = False) -> list[PackInfo]:
        """Knowledge packs of every available layer (nearest layer first, then by folder).

        ``with_hash`` fills :attr:`PackInfo.content_sha256` (reads every file of every pack).
        """
        packs: list[PackInfo] = []
        for layer in self.layers():
            for pack in self._scan_packs(layer):
                if with_hash:
                    pack.content_sha256 = self._pack_hash_or_none(pack)
                packs.append(pack)
        return packs

    def _scan_packs(self, layer: KbLayer) -> list[PackInfo]:
        root = self.layer_root(layer)
        if root is None or not root.is_dir():
            return []
        packs = self._packs_in(layer, list(iter_tree(root)), None)
        return sorted(packs.values(), key=lambda p: p.relpath)

    # --- adding sources -----------------------------------------------------------------------
    def add_pack(
        self,
        path: str | os.PathLike[str],
        scope: KbScope | str = KbScope.PROJECT,
        *,
        replace: bool = False,
        actor: Actor | None = None,
    ) -> PackInfo:
        """Install the knowledge pack at ``path`` (its folder or its ``kbpack.toml``) into ``scope``
        as ``<layer root>/<pack id>/``. A pack already in place is just registered. Not indexed until
        :meth:`refresh`. Raises :class:`KbPackInvalid`, :class:`KbPackExists` (pass ``replace=True``
        to upgrade), :class:`KbNoWorkspace`, :class:`~orange_core.errors.ReadOnlyWorkspace`."""
        src = Path(path).expanduser().resolve()
        if src.is_file() and src.name == MANIFEST_FILE:
            src = src.parent
        manifest = load_manifest(src)
        layer, root = self._writable_root(scope)
        dest = root / manifest.id
        replaced = False
        if dest.resolve() != src:
            root_resolved = root.resolve()
            if root_resolved == src or src in root_resolved.parents:
                raise KbPackInvalid(
                    "a pack folder cannot contain the knowledge folder it is installed into",
                    details={"path": str(src), "target": str(root)},
                )
            if dest.exists() and not replace:
                raise KbPackExists(
                    f"knowledge pack {manifest.id!r} is already installed in the {layer.value} layer",
                    details={"pack_id": manifest.id, "layer": layer.value, "path": str(dest)},
                )
            replaced = dest.exists()
            files = list(iter_tree(src))
            try:
                install_tree(files, dest, replace=replace)
            except FileExistsError as exc:
                raise KbPackExists(
                    f"knowledge pack {manifest.id!r} is already installed", details={"pack_id": manifest.id}
                ) from exc
        info = next((p for p in self._scan_packs(layer) if p.path == dest or p.relpath == manifest.id), None)
        if info is None:  # pragma: no cover - the pack was just written
            info = PackInfo(manifest=manifest, layer=layer, path=dest, relpath=manifest.id)
        info.content_sha256 = self._pack_hash_or_none(info)
        self._commit(
            NewEvent(
                type=KB_PACK_ADDED,
                actor=actor or self.actor,
                subject=manifest.id,
                data={
                    "pack_id": manifest.id,
                    "layer": layer.value,
                    "name": manifest.name,
                    "version": manifest.version,
                    "path": info.relpath,
                    "content_sha256": info.content_sha256,
                    "license": manifest.license,
                    "source": manifest.source,
                    "replaced": replaced,
                },
            )
        )
        self._maybe_write_lock()
        return info

    def add_files(
        self,
        paths: Sequence[str | os.PathLike[str]],
        scope: KbScope | str = KbScope.PROJECT,
        *,
        subdir: str | None = None,
        overwrite: bool = False,
        actor: Actor | None = None,
    ) -> list[Path]:
        """Copy Markdown / text / PDF files (or folders of them, keeping their structure) into the
        ``scope`` layer, optionally below ``subdir``. Identical files already present are kept;
        different ones raise :class:`KbFileExists` unless ``overwrite`` (checked before anything is
        copied). Returns the destination paths. Not indexed until :meth:`refresh`."""
        layer, root = self._writable_root(scope)
        target = root
        if subdir:
            rel = Path(subdir)
            if rel.is_absolute() or any(part in ("..", "") or is_ignored(part) for part in rel.parts):
                raise PermissionDenied("subdir must be a plain relative folder", details={"subdir": subdir})
            target = root / rel
        plan: list[tuple[Path, Path]] = []
        for raw in paths:
            src = Path(raw).expanduser().resolve()
            if src.is_dir():
                found = [(r, p) for r, p in iter_tree(src) if media_type_for(p) is not None]
                if not found:
                    raise KbUnsupportedFile(
                        f"{src} contains no Markdown, text or PDF files", details={"path": str(src)}
                    )
                plan.extend((p, target / src.name / r) for r, p in found)
            elif src.is_file():
                if media_type_for(src) is None:
                    raise KbUnsupportedFile(
                        f"{src.name}: only .md, .markdown, .txt and .pdf files can be added",
                        details={"path": str(src), "suffix": src.suffix},
                    )
                plan.append((src, target / src.name))
            else:
                raise KbUnsupportedFile(f"{src} does not exist", details={"path": str(src)})
        seen: dict[Path, Path] = {}
        for src, dest in plan:
            if dest in seen and seen[dest] != src:
                raise KbFileExists(
                    f"two of the given files would both be copied to {dest.name}",
                    details={"path": str(dest), "sources": [str(seen[dest]), str(src)]},
                )
            seen[dest] = src
        copies: list[tuple[Path, Path]] = []
        for src, dest in plan:
            if dest.exists():
                if dest.resolve() == src or sha256_file(dest) == sha256_file(src):
                    continue
                if not overwrite:
                    raise KbFileExists(
                        f"{dest.name} already exists in the {layer.value} knowledge folder",
                        details={"path": str(dest), "layer": layer.value},
                    )
            copies.append((src, dest))
        for src, dest in copies:
            _copy_file_atomic(src, dest)
        if copies:
            relpaths = sorted(dest.relative_to(root).as_posix() for _, dest in copies)
            self._commit(
                NewEvent(
                    type=KB_FILES_ADDED,
                    actor=actor or self.actor,
                    subject=layer.value,
                    data={"layer": layer.value, "files": relpaths, "count": len(relpaths)},
                )
            )
        return [dest for _, dest in plan]

    # --- indexing -----------------------------------------------------------------------------
    async def refresh(
        self,
        layers: Iterable[KbLayer | str] | None = None,
        *,
        rebuild: bool = False,
        actor: Actor | None = None,
    ) -> RefreshReport:
        """Bring the indexes of ``layers`` (default: all available) up to date with their folders.

        Unchanged files (same SHA-256) are skipped; an index built with another embedder or chunker
        is rebuilt (``rebuild=True`` forces it). A layer whose index has vectors while this knowledge
        base has no embedder is **skipped** with an ``embedder_missing`` problem (``rebuild=True``
        rebuilds it keyword-only). Writes ``kb.indexed`` for every layer that changed and refreshes
        ``kb.lock.json`` when a workspace is present (a lock failure is a problem, not an error).
        """
        wanted = {KbLayer(layer) for layer in layers} if layers is not None else None
        report = RefreshReport()
        for layer in self.layers():
            if wanted is not None and layer not in wanted:
                continue
            scan = await asyncio.to_thread(self._scan, layer)
            report.problems.extend(scan.problems)
            retriever = self.retriever(layer)
            meta = await asyncio.to_thread(retriever.read_meta)
            if not scan.sources and meta is None:
                continue  # nothing to index and no index to clean up
            try:
                result = await retriever.sync(scan.sources, rebuild=rebuild)
            except KbEmbedderMissing as exc:
                log.warning("not refreshing the %s knowledge index: %s", layer.value, exc.message)
                report.problems.append(
                    KbProblem(
                        code=KbProblemCode.EMBEDDER_MISSING,
                        layer=layer,
                        args={"model_id": str(exc.details.get("model_id") or "")},
                        message=exc.message,
                    )
                )
                continue
            report.layers.append(result)
            if result.changed:
                self._commit(
                    NewEvent(
                        type=KB_INDEXED,
                        actor=actor or self.actor,
                        subject=layer.value,
                        data={
                            "layer": layer.value,
                            "added": len(result.added),
                            "updated": len(result.updated),
                            "removed": len(result.removed),
                            "unchanged": result.unchanged,
                            "failed": len(result.failed),
                            "docs": result.docs,
                            "chunks": result.chunks,
                            "rebuilt": result.rebuilt,
                            "rebuild_reasons": list(result.rebuild_reasons),
                            "fts_backend": result.fts_backend,
                            "embedder_model_id": result.embedder_model_id,
                        },
                    )
                )
        report.lock_written = await asyncio.to_thread(self._maybe_write_lock, report.problems)
        return report

    def status(self) -> list[IndexStatus]:
        """Index status of every available layer (nearest first)."""
        return [self.retriever(layer).status() for layer in self.layers()]

    @property
    def needs_rebuild(self) -> bool:
        return any(s.needs_rebuild for s in self.status())

    # --- search -------------------------------------------------------------------------------
    async def search(self, query: str, k: int = 8, filters: SearchFilters | None = None) -> list[Hit]:
        """Search every available layer (or ``filters.layers``) and merge: score × :data:`LAYER_BOOST`,
        identical passages kept once (nearest layer), best first."""
        if k <= 0 or not query.strip():
            return []
        order = {layer: i for i, layer in enumerate(KB_LAYERS_NEAREST_FIRST)}
        merged: dict[str, Hit] = {}
        for layer in self.layers():
            if filters is not None and filters.layers is not None and layer not in filters.layers:
                continue
            for hit in await self.retriever(layer).search(query, k, filters):
                boosted = hit.model_copy(update={"score": hit.score * LAYER_BOOST[layer]})
                key = hashlib.sha256(" ".join(hit.text.split()).encode("utf-8")).hexdigest()
                current = merged.get(key)
                if current is None or (boosted.score, -order[layer]) > (current.score, -order[current.layer]):
                    merged[key] = boosted
        ranked = sorted(merged.values(), key=lambda h: (-h.score, order[h.layer], h.chunk_id))
        return ranked[:k]

    # --- lock & events ------------------------------------------------------------------------
    def lock(self, problems: list[KbProblem] | None = None) -> KbLock:
        """The current ``kb.lock.json`` content (packs of all layers, effective skills, embedder).

        ``embedder`` is the model the project index was built with (from its metadata), falling back
        to the previous lock, then to this knowledge base's embedder — never the mere absence of an
        embedder in this instance. A pack that cannot be read is locked with ``content_sha256=None``
        (and reported in ``problems``).
        """
        from orange_core.skills import list_skills

        packs = [
            LockedPack(
                layer=p.layer.value,
                id=p.manifest.id,
                version=p.manifest.version,
                name=p.manifest.name,
                path=p.relpath,
                content_sha256=self._pack_hash_or_none(p, problems),
                license=p.manifest.license,
                source=p.manifest.source,
                embedding_model=p.manifest.embedding_model,
            )
            for p in self.list_packs()
        ]
        skills = []
        for s in list_skills(self.workspace):
            builtin = s.origin is not None and s.origin.kind == "builtin"
            skills.append(
                LockedSkill(
                    name=s.name,
                    layer=s.layer.value,
                    content_sha256=s.content_sha256,
                    skill_version=s.skill_version,
                    builtin_orange_version=s.origin.orange_version if builtin and s.origin else None,
                    builtin_sha256=s.origin.content_sha256 if builtin and s.origin else None,
                )
            )
        return KbLock(
            embedder=self._locked_embedder(),
            index=LockedIndex(chunker=self.chunking.fingerprint()),
            packs=packs,
            skills=skills,
        )

    def _locked_embedder(self) -> LockedEmbedder | None:
        """The embedder to pin: the project index's (the truth once it exists), else this knowledge
        base's, else whatever the previous lock pinned."""
        if self.workspace is not None:
            meta = self.retriever(KbLayer.PROJECT).read_meta()
            if meta is not None:
                if meta.embedder_model_id and meta.embedder_dimensions:
                    return LockedEmbedder(
                        model_id=meta.embedder_model_id, dimensions=meta.embedder_dimensions
                    )
                return None  # a keyword-only index
        if self.embedder is not None:
            return LockedEmbedder(model_id=self.embedder.model_id, dimensions=int(self.embedder.dimensions))
        previous = self.read_lock()
        return previous.embedder if previous is not None else None

    def read_lock(self) -> KbLock | None:
        """``kb.lock.json`` as written (``None`` without a workspace or file)."""
        if self.workspace is None:
            return None
        return read_kb_lock(self.workspace.paths.kb_lock)

    def write_lock(self, problems: list[KbProblem] | None = None) -> bool:
        """Write ``.orange/kb.lock.json`` if it changed. Raises :class:`KbNoWorkspace` without a workspace."""
        if self.workspace is None:
            raise KbNoWorkspace("kb.lock.json belongs to a workspace")
        if self.workspace.read_only:
            raise ReadOnlyWorkspace("this workspace is read-only (written by a newer Orange)")
        return write_kb_lock(self.workspace.paths.kb_lock, self.lock(problems))

    def _maybe_write_lock(self, problems: list[KbProblem] | None = None) -> bool:
        """Best effort: the operation that called it already succeeded (index updated, event
        committed), so a lock failure is logged and reported, never raised."""
        if self.workspace is None or self.workspace.read_only:
            return False
        try:
            return self.write_lock(problems)
        except (OSError, OrangeError) as exc:
            log.warning("could not write kb.lock.json: %s", exc)
            if problems is not None:
                problems.append(
                    KbProblem(code=KbProblemCode.LOCK_FAILED, path="kb.lock.json", message=str(exc))
                )
            return False

    def _commit(self, event: NewEvent) -> None:
        ws = self.workspace
        if ws is None or ws.read_only:
            return
        ws.commit(event)


def _enclosing_pack(rel: str, packs: dict[str, PackInfo]) -> PackInfo | None:
    """Nearest pack folder containing ``rel`` (``""`` is the layer root itself)."""
    parent = rel.rpartition("/")[0]
    while True:
        pack = packs.get(parent)
        if pack is not None:
            return pack
        if not parent:
            return None
        parent = parent.rpartition("/")[0]


def _copy_file_atomic(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp", dir=dest.parent)
    os.close(fd)
    try:
        shutil.copyfile(src, tmp)
        os.replace(tmp, dest)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
