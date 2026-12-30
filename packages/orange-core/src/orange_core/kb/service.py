"""The knowledge base: layered sources, incremental indexing and cross-layer search (plan §5.8, §D8).

Layers (nearest first) and their source folders:

* ``session`` (L4) — files attached to one chat conversation (:mod:`orange_core.kb.session`; only in the
  view :meth:`KnowledgeBase.with_session` returns; no events, not in ``kb.lock.json``)
* ``project`` (L3) — ``<workspace>/knowledge`` (only when the knowledge base has a workspace)
* ``references``   — ``<workspace>/references/parsed``: the full texts of library entries that
  ``orange ref fetch`` fetched (read-only: no packs, no ``add_files``; index
  ``.orange-cache/index/kb-references``; ``docs/dev/REFERENCES.md``)
* ``user`` (L2)    — ``~/.orange/knowledge``
* ``builtin`` (L0) — ``content/kb`` shipped with Orange (none in build v0.1; read-only)

Index folders: the project layer's under the workspace cache (``.orange-cache/index/kb``); the user and
builtin layers' under ``~/.orange/cache/index/kb/<embedder>/`` — one folder per embedder
(``keyword`` without one), so workspaces with different embedders never rebuild each other's index.

A layer folder holds *knowledge packs* (any folder containing ``kbpack.toml``; a file belongs to the
nearest enclosing pack) and loose Markdown / text / PDF files. Hidden files and folders are ignored.

* :meth:`KnowledgeBase.add_pack` / :meth:`KnowledgeBase.add_files` copy sources into the user or
  project layer (they do not index; call :meth:`KnowledgeBase.refresh`).
* :meth:`KnowledgeBase.refresh` re-indexes incrementally by content hash (one
  :class:`~orange_core.kb.retriever.LanceRetriever` per layer) and rebuilds a layer when its index was
  built with another embedder / chunker.
* :meth:`KnowledgeBase.search` queries every layer and merges the rank-based scores, multiplying them by
  :data:`LAYER_BOOST` so the nearest layer wins close calls; identical passages found in several
  layers are returned once (nearest copy). With a ``reranker`` (the ``reranker`` role) the best
  :data:`RERANK_CANDIDATES` fused hits are reordered by it (plan §D8: BM25 + vectors + RRF + rerank);
  a reranker failure keeps the fused order.
* :meth:`KnowledgeBase.grep` finds passages that contain a phrase literally (the "ripgrep" half of
  §D8), in the indexed — visible — text.
* :meth:`KnowledgeBase.refresh_if_needed` re-indexes only when a layer folder changed (a stat-only
  fingerprint: paths, sizes, modification times — no new dependency, no file-system watcher). It is
  single-flight: concurrent callers share one refresh. The server polls it for every open workspace
  (``orange_server.knowledge``); with ``auto_refresh=True`` search and grep call it first (waiting at
  most :data:`AUTO_REFRESH_WAIT_S` seconds, then searching the index as it is).
* **Back-off.** Layers are refreshed independently. A layer whose refresh failed is not retried for the
  same folder state before :data:`REFRESH_RETRY_MIN_S` seconds, doubling with every failure up to
  :data:`REFRESH_RETRY_MAX_S` (a change in the folder is retried at once). When the embedding model
  fails, the files are indexed with any missing vectors (keyword-searchable) and adding their vectors is
  retried on the same schedule (:attr:`KnowledgeBase.next_retry_at`). Search and grep never wait for a layer that
  is backing off, nor for such a vector retry; :meth:`KnowledgeBase.refresh_now` ignores the back-off.
  A failed strict refresh leaves an existing vector retry in place, and a session read schedules its due
  vector retry without waiting; the retry itself never touches the session's idle marker.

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
import contextlib
import contextvars
import hashlib
import json
import logging
import math
import os
import re
import shutil
import tempfile
import time
from collections import OrderedDict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

from orange_core.budget.meter import in_durable_job
from orange_core.errors import BudgetExceeded, OrangeError, PermissionDenied, ReadOnlyWorkspace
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
from orange_core.kb.session import session_files_dir, session_index_dir, touch_session, validate_session_id
from orange_core.paths import home_paths
from orange_core.runtime_api import Embedder, Reranker

if TYPE_CHECKING:
    from orange_core.workspace import Workspace

__all__ = [
    "AUTO_REFRESH_WAIT_S",
    "LAYER_BOOST",
    "MAX_SOURCE_BYTES",
    "REFRESH_RETRY_MAX_S",
    "REFRESH_RETRY_MIN_S",
    "RERANK_CANDIDATES",
    "RERANK_MAX_CHARS",
    "KnowledgeBase",
    "RefreshReport",
    "builtin_kb_root",
    "read_builtin_kb_manifest",
    "write_builtin_kb_manifest",
]

log = logging.getLogger(__name__)

#: Multiplier applied to each layer's RRF scores when layers are merged (nearest layer boosted).
#: With RRF's k=60, a project hit at rank ≤ 3 outranks a user hit at rank 1.
LAYER_BOOST: dict[KbLayer, float] = {
    KbLayer.SESSION: 1.15,
    KbLayer.PROJECT: 1.10,
    KbLayer.REFERENCES: 1.08,
    KbLayer.USER: 1.05,
    KbLayer.BUILTIN: 1.0,
}
#: With a reranker, at least this many fused hits (and at least ``2 × k``) are reordered by it.
RERANK_CANDIDATES = 20
#: Characters of a passage sent to the reranker.
RERANK_MAX_CHARS = 4000
#: ``auto_refresh``: how long a search waits for a pending refresh before using the index as it is.
AUTO_REFRESH_WAIT_S = 15.0
#: First retry of a failed layer refresh (or of vectors the embedding model did not return), in seconds;
#: doubled with every further failure up to :data:`REFRESH_RETRY_MAX_S`.
REFRESH_RETRY_MIN_S = 30.0
REFRESH_RETRY_MAX_S = 3600.0
#: The same limit when the vectors wait for a price or for more budget: such a retry sends no request
#: while it is still refused, and indexing goes on soon after the user has fixed it.
REFUSED_RETRY_MAX_S = 300.0
#: Session views kept per knowledge base (:meth:`KnowledgeBase.with_session`).
_SESSION_VIEWS = 32
#: Source files larger than this are not indexed (reported as a problem).
MAX_SOURCE_BYTES = 256 * 1024 * 1024
_RACY_SECONDS = 3.0


def _running_loop() -> asyncio.AbstractEventLoop | None:
    try:
        return asyncio.get_running_loop()
    except RuntimeError:
        return None


def _retry_delay(attempts: int, limit: float = REFRESH_RETRY_MAX_S) -> float:
    return min(limit, REFRESH_RETRY_MIN_S * 2 ** max(0, min(attempts, 32) - 1))


@dataclass
class _Retry:
    """A layer to retry later: its refresh ``failed`` (for folder state ``fingerprint``), or it was
    indexed but some of its ``vectors`` are missing (the embedding model failed)."""

    kind: Literal["failed", "vectors"]
    fingerprint: str
    attempts: int
    at: float
    """``time.time()`` of the next attempt."""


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
            *(p for r in self.layers for p in r.hidden_text.values()),
            *(r.embed_failed for r in self.layers if r.embed_failed is not None),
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
    its ``model_id`` is stored with every index and in ``kb.lock.json``. ``reranker`` (a
    :class:`~orange_core.runtime_api.Reranker`) reorders the fused hits. ``fts_backend`` and
    ``chunking`` are passed to each layer's :class:`~orange_core.kb.retriever.LanceRetriever`.
    ``builtin_root`` overrides ``content/kb`` (tests). ``actor`` is recorded on events.
    ``auto_refresh``: search and grep first bring changed layers up to date
    (:meth:`refresh_if_needed`). ``on_embedder_missing``: what a refresh does with an index that has
    vectors while this knowledge base has no embedder — ``"skip"`` it (an ``embedder_missing``
    problem; the embedder is configured but not usable right now) or ``"rebuild"`` it keyword-only
    (the user removed the embedder on purpose).
    """

    def __init__(
        self,
        workspace: Workspace | None = None,
        *,
        embedder: Embedder | None = None,
        reranker: Reranker | None = None,
        fts_backend: FtsBackend = "auto",
        chunking: ChunkingOptions | None = None,
        builtin_root: Path | None = None,
        actor: Actor | None = None,
        auto_refresh: bool = False,
        on_embedder_missing: Literal["skip", "rebuild"] = "skip",
    ) -> None:
        self.workspace = workspace
        self.embedder = embedder
        self.reranker = reranker
        self.fts_backend: FtsBackend = fts_backend
        self.chunking = chunking or ChunkingOptions()
        self._builtin_root = builtin_root
        self.actor = actor or Actor.system("kb")
        self.auto_refresh = auto_refresh
        self.on_embedder_missing: Literal["skip", "rebuild"] = on_embedder_missing
        self._retrievers: dict[KbLayer, LanceRetriever] = {}
        self._hash_cache: dict[tuple[str, int, int], str] = {}
        self._parent: KnowledgeBase | None = None
        self._session_id: str | None = None
        self._sessions: OrderedDict[str, KnowledgeBase] = OrderedDict()
        self._fingerprints: dict[KbLayer, str] = {}
        self._refresh_task: asyncio.Task[RefreshReport | None] | None = None
        self._refresh_loop: asyncio.AbstractEventLoop | None = None
        self._refresh_retry_only = False
        """The running refresh only retries vectors (no folder changed): searches do not wait for it."""
        self._retries: dict[KbLayer, _Retry] = {}
        #: The last background refresh (:meth:`refresh_if_needed`): report, finish time, error.
        self.last_report: RefreshReport | None = None
        self.last_refresh_at: float | None = None
        self.last_error: str | None = None

    def __repr__(self) -> str:
        ws = self.workspace.root if self.workspace is not None else None
        return f"<KnowledgeBase workspace={ws} embedder={self.embedder.model_id if self.embedder else None}>"

    # --- layout -------------------------------------------------------------------------------
    def layers(self) -> list[KbLayer]:
        """Layers available to this knowledge base, nearest first."""
        return [layer for layer in KB_LAYERS_NEAREST_FIRST if self.layer_root(layer) is not None]

    def _own_layers(self) -> list[KbLayer]:
        """The layers this instance indexes itself (a session view: only its session layer)."""
        if self._parent is not None:
            return [KbLayer.SESSION]
        return [layer for layer in self.layers() if layer is not KbLayer.SESSION]

    @property
    def session_id(self) -> str | None:
        """The chat session of a :meth:`with_session` view (``None`` otherwise)."""
        return self._session_id

    def layer_root(self, layer: KbLayer | str) -> Path | None:
        """Source folder of ``layer`` (may not exist yet); ``None`` when the layer is unavailable."""
        layer = KbLayer(layer)
        if layer is KbLayer.SESSION:
            if self.workspace is None or self._session_id is None:
                return None
            return session_files_dir(self.workspace, self._session_id)
        if layer is KbLayer.PROJECT:
            return self.workspace.paths.knowledge if self.workspace is not None else None
        if layer is KbLayer.REFERENCES:
            return self.workspace.paths.references_parsed if self.workspace is not None else None
        if layer is KbLayer.USER:
            return home_paths().knowledge
        return self._builtin_root if self._builtin_root is not None else builtin_kb_root()

    def index_dir(self, layer: KbLayer | str) -> Path:
        """LanceDB directory holding ``layer``'s table (project: workspace cache; session: the session
        folder; user / builtin: Orange home, one folder per embedder — :meth:`embedder_slug`)."""
        layer = KbLayer(layer)
        if layer is KbLayer.SESSION:
            if self.workspace is None or self._session_id is None:
                raise KbNoWorkspace("the session layer needs a workspace and a session")
            return session_index_dir(self.workspace, self._session_id)
        if layer is KbLayer.PROJECT:
            if self.workspace is None:
                raise KbNoWorkspace("the project layer needs a workspace")
            return self.workspace.paths.index / "kb"
        if layer is KbLayer.REFERENCES:
            if self.workspace is None:
                raise KbNoWorkspace("the references layer needs a workspace")
            return self.workspace.paths.index / "kb-references"
        return home_paths().cache / "index" / "kb" / self.embedder_slug()

    def embedder_slug(self) -> str:
        """Folder name for the shared (user / builtin) indexes of this embedder: ``keyword`` without
        one, else a readable part of its ``model_id`` and a hash of it."""
        if self.embedder is None:
            return "keyword"
        model_id = str(self.embedder.model_id)
        readable = re.sub(r"[^A-Za-z0-9._-]+", "-", model_id).strip("-.")[:40] or "embedder"
        return f"{readable}-{hashlib.sha256(model_id.encode('utf-8')).hexdigest()[:8]}"

    def update_models(self, *, embedder: Embedder | None, reranker: Reranker | None) -> None:
        """Replace rebuilt model wiring without losing indexes, retrievers or cached session views."""
        self.embedder = embedder
        self.reranker = reranker
        for retriever in self._retrievers.values():
            retriever.embedder = embedder
        for view in self._sessions.values():
            view.embedder = embedder
            view.reranker = reranker
            for retriever in view._retrievers.values():
                retriever.embedder = embedder

    def with_session(self, session_id: str) -> KnowledgeBase:
        """A view of this knowledge base with the ``session`` layer (L4) of chat session ``session_id``
        added (files attached to that conversation, :mod:`orange_core.kb.session`). The other layers
        are shared with this instance (same retrievers, same refreshes). Needs a workspace."""
        root = self._parent or self
        if root.workspace is None:
            raise KbNoWorkspace("the session layer needs a workspace")
        validate_session_id(session_id)
        view = root._sessions.get(session_id)
        if view is not None:
            root._sessions.move_to_end(session_id)
            return view
        view = KnowledgeBase(
            root.workspace,
            embedder=root.embedder,
            reranker=root.reranker,
            fts_backend=root.fts_backend,
            chunking=root.chunking,
            builtin_root=root._builtin_root,
            actor=root.actor,
            auto_refresh=root.auto_refresh,
            on_embedder_missing="rebuild",  # a session index is temporary: never keep stale vectors
        )
        view._parent = root
        view._session_id = session_id
        root._sessions[session_id] = view
        while len(root._sessions) > _SESSION_VIEWS:
            root._sessions.popitem(last=False)
        return view

    def forget_session(self, session_id: str) -> None:
        """Drop the cached view of a session (after its files were deleted)."""
        (self._parent or self)._sessions.pop(session_id, None)

    def retriever(self, layer: KbLayer | str) -> LanceRetriever:
        """The (cached) per-layer retriever (a session view shares its parent's for the other layers)."""
        layer = KbLayer(layer)
        if self._parent is not None and layer is not KbLayer.SESSION:
            return self._parent.retriever(layer)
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
                check_open=self._check_open if self.workspace is not None else None,
            )
            self._retrievers[layer] = retriever
        return retriever

    def _check_open(self) -> None:
        """Raise ``workspace.closed`` once the workspace was closed or its folder disappeared: a
        refresh stops at its next step instead of writing into a cache folder that may be moved,
        rolled back or deleted meanwhile (every layer stops — the knowledge base of the reopened
        workspace refreshes them again)."""
        ws = self.workspace
        if ws is not None and (ws.closed or not ws.paths.orange_toml.is_file()):
            from orange_core.workspace import WorkspaceClosed

            raise WorkspaceClosed(
                "this workspace was closed (it was reopened by Orange); try again",
                details={"path": str(ws.root)},
            )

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
            if layer is KbLayer.SESSION:
                continue  # attachments are loose files, never packs (and never locked)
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
        """Bring the indexes of ``layers`` (default: all this instance indexes — a session view: its
        session layer) up to date with their folders.

        Unchanged files (same SHA-256) are skipped; an index built with another embedder or chunker
        is rebuilt (``rebuild=True`` forces it). A layer whose index has vectors while this knowledge
        base has no embedder is **skipped** with an ``embedder_missing`` problem (``rebuild=True``
        or ``on_embedder_missing="rebuild"`` rebuilds it keyword-only). An ordinary embedding provider
        failure does not fail the refresh: the files are indexed without vectors (``embed_failed`` problem).
        Budget and unknown-price refusals keep their original error. Writes
        ``kb.indexed`` for every layer that changed (never for the session layer) and refreshes
        ``kb.lock.json`` when a workspace is present (a lock failure is a problem, not an error). The
        layers are refreshed independently: when one fails, the others are still refreshed and the
        first error is raised at the end.
        """
        report, errors = await self._refresh_layers(layers, rebuild=rebuild, actor=actor, strict_embed=True)
        if errors:
            raise next(iter(errors.values()))
        return report

    async def _refresh_layers(
        self,
        layers: Iterable[KbLayer | str] | None,
        *,
        rebuild: bool,
        actor: Actor | None,
        strict_embed: bool = False,
    ) -> tuple[RefreshReport, dict[KbLayer, Exception]]:
        """:meth:`refresh` without raising: the report of the layers that were refreshed and the error
        of each layer that failed."""
        wanted = {KbLayer(layer) for layer in layers} if layers is not None else set(self._own_layers())
        report = RefreshReport()
        errors: dict[KbLayer, Exception] = {}
        for layer in self.layers():
            if layer not in wanted:
                continue
            try:
                result = await self._refresh_layer(layer, report, rebuild=rebuild, strict_embed=strict_embed)
                if result is None:
                    continue
                report.layers.append(result)
                if result.changed and layer is not KbLayer.SESSION:
                    self._commit(self._indexed_event(layer, result, actor))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                closed = getattr(exc, "code", None) == "workspace.closed"  # stopped on purpose (_check_open)
                log.log(
                    logging.INFO if closed else logging.WARNING,
                    "refreshing the %s knowledge index failed: %s",
                    layer.value,
                    getattr(exc, "message", None) or exc,
                )
                errors[layer] = exc
        if any(layer is not KbLayer.SESSION for layer in wanted):
            report.lock_written = await asyncio.to_thread(self._maybe_write_lock, report.problems)
        return report, errors

    def _indexed_event(self, layer: KbLayer, result: SyncReport, actor: Actor | None) -> NewEvent:
        return NewEvent(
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
                "vectors_added": len(result.vectors_added),
                "vectors_pending": len(result.vectors_pending),
            },
        )

    async def _refresh_layer(
        self, layer: KbLayer, report: RefreshReport, *, rebuild: bool, strict_embed: bool = False
    ) -> SyncReport | None:
        """Scan and sync one layer (scan problems and ``embedder_missing`` go to ``report``); ``None``
        when there was nothing to do or the layer was skipped."""
        self._check_open()
        scan = await asyncio.to_thread(self._scan, layer)
        report.problems.extend(scan.problems)
        retriever = self.retriever(layer)
        meta = await asyncio.to_thread(retriever.read_meta)
        if not scan.sources and meta is None:
            return None  # nothing to index and no index to clean up
        try:
            try:
                return await retriever.sync(scan.sources, rebuild=rebuild, strict_embed=strict_embed)
            except KbEmbedderMissing:
                if self.on_embedder_missing != "rebuild":
                    raise
                log.info("rebuilding the %s knowledge index without vectors", layer.value)
                return await retriever.sync(scan.sources, rebuild=True, strict_embed=strict_embed)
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
            return None

    # --- refresh on change --------------------------------------------------------------------
    def _fingerprint(self, layer: KbLayer) -> tuple[str, float]:
        """Stat-only fingerprint of a layer folder (relpaths, sizes, modification times of the files
        a refresh would look at) and the newest modification time."""
        root = self.layer_root(layer)
        if root is None or not root.is_dir():
            return "", 0.0
        digest = hashlib.sha256()
        newest = 0.0
        for rel, path in iter_tree(root):
            if path.name != MANIFEST_FILE and media_type_for(path) is None:
                continue
            try:
                st = path.stat()
            except OSError:
                continue
            digest.update(f"{rel}\0{st.st_size}\0{st.st_mtime_ns}\n".encode("utf-8", "surrogatepass"))
            newest = max(newest, st.st_mtime)
        return digest.hexdigest(), newest

    def _stale(self, settle_s: float = 0.0, *, retries: bool = True) -> dict[KbLayer, str]:
        """Own layers to refresh → their fingerprint now: the folder changed since the last refresh
        (except a failed folder state whose retry time has not come — module docstring, back-off),
        and with ``retries`` the layers whose missing vectors are due for another try. With
        ``settle_s``, a layer with a file modified less than ``settle_s`` seconds ago waits (a copy may
        still be running)."""
        out: dict[KbLayer, str] = {}
        now = time.time()
        for layer in self._own_layers():
            fingerprint, newest = self._fingerprint(layer)
            retry = self._retries.get(layer)
            if self._fingerprints.get(layer) == fingerprint:
                if retries and retry is not None and retry.kind == "vectors" and now >= retry.at:
                    out[layer] = fingerprint
                continue
            if retry is not None and retry.kind == "failed" and retry.fingerprint == fingerprint and now < retry.at:
                continue  # this folder state just failed: back off
            if settle_s > 0 and now - newest < settle_s:
                continue
            out[layer] = fingerprint
        return out

    def stale_layers(self) -> list[KbLayer]:
        """Layers this instance indexes whose folder changed since their last refresh (all of them
        before the first one), except those backing off after a failure."""
        return list(self._stale(retries=False))

    @property
    def next_retry_at(self) -> float | None:
        """``time.time()`` of the next retry of a failed layer refresh or of missing vectors (``None``:
        nothing to retry)."""
        return min((r.at for r in self._retries.values()), default=None)

    @property
    def refreshing(self) -> bool:
        """A background refresh (:meth:`refresh_if_needed`) is running."""
        task = self._refresh_task
        return task is not None and not task.done()

    def wait_refreshes(self, timeout: float) -> bool:
        """Block (in a thread other than the event loop's) until no refresh of this knowledge base or of
        its session views runs; ``False`` when ``timeout`` seconds ran out first. Once the workspace is
        closed, a refresh stops at its next step (:meth:`_check_open`; a file being read or an embedding
        request is abandoned, only a write in progress is finished), so this is how the server makes sure
        nothing writes into the cache folder before it moves the folder or rolls the workspace back."""
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            try:
                views = (self, *self._sessions.values())
            except RuntimeError:  # the views changed while being listed (the loop thread): look again
                time.sleep(0.001)
                continue
            if all(view._refresh_task is None or view._refresh_task.done() for view in views):
                return True
            loop = self._refresh_loop
            if (loop is not None and _running_loop() is loop) or time.monotonic() >= deadline:
                return False  # still running (and on this very thread's loop it cannot end while we wait)
            time.sleep(0.02)

    async def _run_refresh(
        self,
        stale: dict[KbLayer, str],
        *,
        rebuild: bool = False,
        actor: Actor | None = None,
        strict_embed: bool = False,
        after: asyncio.Task[RefreshReport | None] | None = None,
    ) -> RefreshReport | None:
        """The body of the single-flight refresh task. The layers that succeeded are recorded; a failed
        layer and missing vectors are retried after a back-off (module docstring). Failures are recorded
        (:attr:`last_error`) and raised to whoever awaits the task (:meth:`refresh_now`);
        :meth:`refresh_if_needed` swallows them."""
        if after is not None and not after.done():
            with contextlib.suppress(Exception):
                await asyncio.shield(after)  # one refresh at a time per knowledge base
        report, errors = await self._refresh_layers(
            list(stale), rebuild=rebuild, actor=actor, strict_embed=strict_embed
        )
        now = time.time()
        synced = {r.layer: r for r in report.layers}
        for layer, fingerprint in stale.items():
            previous = self._retries.get(layer)
            if layer in errors:  # not recorded as done: retried for this folder state after a back-off
                if previous is not None and previous.kind == "vectors" and previous.fingerprint == fingerprint:
                    # Only vectors are missing, and they stay due: after a failed manual refresh at the same
                    # time as before, after a failed retry later (each try may buy them again).
                    if not strict_embed:
                        attempts = previous.attempts + 1
                        self._retries[layer] = _Retry(
                            "vectors", fingerprint, attempts, now + _retry_delay(attempts)
                        )
                    continue
                attempts = 1
                if previous is not None and previous.kind == "failed" and previous.fingerprint == fingerprint:
                    attempts = previous.attempts + 1
                self._retries[layer] = _Retry("failed", fingerprint, attempts, now + _retry_delay(attempts))
                continue
            self._fingerprints[layer] = fingerprint
            result = synced.get(layer)
            if result is not None and result.embed_failed is not None and result.vectors_pending:
                attempts = previous.attempts + 1 if previous is not None and previous.kind == "vectors" else 1
                refused = "reason" in result.embed_failed.args  # price unknown or budget used up
                delay = _retry_delay(attempts, REFUSED_RETRY_MAX_S if refused else REFRESH_RETRY_MAX_S)
                self._retries[layer] = _Retry("vectors", fingerprint, attempts, now + delay)
            else:
                self._retries.pop(layer, None)
        if len(errors) < len(stale):
            self.last_report = report
            self.last_refresh_at = now
        if errors:
            exc = next(iter(errors.values()))
            self.last_error = str(getattr(exc, "message", None) or exc)[:500]
            raise exc
        self.last_error = None
        return report

    def _start(
        self, loop: asyncio.AbstractEventLoop, stale: dict[KbLayer, str], **kwargs: Any
    ) -> asyncio.Task[RefreshReport | None]:
        previous = self._refresh_task if self._refresh_loop is loop else None
        task = loop.create_task(
            self._run_refresh(stale, after=previous, **kwargs),
            name="orange-kb-refresh",
            context=contextvars.Context(),
        )
        # a refresh nobody waits for must not log "exception was never retrieved"
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
        self._refresh_task = task
        self._refresh_loop = loop
        self._refresh_retry_only = not kwargs.get("rebuild") and all(
            self._fingerprints.get(layer) == fingerprint for layer, fingerprint in stale.items()
        )
        return task

    async def refresh_now(
        self, *, rebuild: bool = False, wait_s: float | None = None, actor: Actor | None = None
    ) -> RefreshReport | None:
        """Refresh every layer this instance indexes now (``rebuild``: from scratch), in the same
        single-flight slot as :meth:`refresh_if_needed` (it starts after a running refresh). ``wait_s``
        as there; when waited for until the end, a failure is raised."""
        loop = asyncio.get_running_loop()
        if self._parent is not None:
            await self._parent.refresh_if_needed(wait_s=wait_s)
        stale = {layer: (await asyncio.to_thread(self._fingerprint, layer))[0] for layer in self._own_layers()}
        task = self._start(loop, stale, rebuild=rebuild, actor=actor, strict_embed=True)
        if wait_s is None:
            return await asyncio.shield(task)
        done, _ = await asyncio.wait({task}, timeout=max(0.0, wait_s)) if wait_s > 0 else (set(), set())
        if task in done and not task.cancelled() and task.exception() is None:
            return task.result()
        return None

    async def refresh_if_needed(
        self, *, wait_s: float | None = None, settle_s: float = 0.0, retries: bool = True
    ) -> RefreshReport | None:
        """Refresh the layers whose folder changed (:meth:`stale_layers`), sharing one refresh between
        concurrent callers. ``wait_s``: wait at most that long (``None``: until done; ``0``: start it
        and return). ``retries``: also retry missing vectors that are due (the watcher); without, a
        running refresh that only retries vectors is not waited for (search). Layers backing off after
        a failure are left alone (module docstring). Returns the report of the refresh waited for,
        ``None`` when nothing changed, the wait ran out or the refresh failed (logged; never raises
        except on cancellation — the refresh itself is shielded from it). A session view first
        refreshes its parent."""
        loop = asyncio.get_running_loop()
        deadline = None if wait_s is None else loop.time() + max(0.0, wait_s)
        if self.workspace is not None and (
            self.workspace.closed or not self.workspace.paths.orange_toml.is_file()
        ):
            return None  # the reopened workspace's knowledge base refreshes it
        try:
            if self._parent is not None:
                await self._parent.refresh_if_needed(wait_s=wait_s, settle_s=settle_s, retries=retries)
            task = self._refresh_task
            running = task is not None and not task.done() and self._refresh_loop is loop
            if running and not retries and self._refresh_retry_only:
                # only missing vectors are being retried: the index is searchable as it is. A folder
                # change is indexed after that retry, without making this caller wait for the retry.
                stale = await asyncio.to_thread(self._stale, settle_s, retries=False)
                if stale and self._refresh_task is task:
                    self._start(loop, stale)
                return None
            if not running:
                stale = await asyncio.to_thread(self._stale, settle_s, retries=retries)
                if not stale:
                    return None
                task = self._refresh_task
                if task is None or task.done() or self._refresh_loop is not loop:
                    task = self._start(loop, stale)
            assert task is not None
            if deadline is None:
                return await asyncio.shield(task)
            remaining = deadline - loop.time()
            if remaining <= 0:
                return None
            done, _ = await asyncio.wait({task}, timeout=remaining)
            return task.result() if task in done else None
        except asyncio.CancelledError:
            raise
        except Exception:  # the failure is logged and kept in last_error by _run_refresh
            return None

    def status(self) -> list[IndexStatus]:
        """Index status of every available layer (nearest first)."""
        return [self.retriever(layer).status() for layer in self.layers()]

    @property
    def needs_rebuild(self) -> bool:
        return any(s.needs_rebuild for s in self.status())

    # --- search -------------------------------------------------------------------------------
    def _start_due_vectors(self) -> None:
        """Start this instance's due retry of missing vectors, if any, without waiting for it."""
        if self.refreshing or (
            self.workspace is not None
            and (self.workspace.closed or not self.workspace.paths.orange_toml.is_file())
        ):
            return
        now = time.time()
        due = {
            layer: retry.fingerprint
            for layer, retry in self._retries.items()
            if retry.kind == "vectors" and now >= retry.at
        }
        if due:
            self._start(asyncio.get_running_loop(), due)

    async def _before_read(self) -> None:
        if self.auto_refresh:
            await self.refresh_if_needed(wait_s=AUTO_REFRESH_WAIT_S, retries=False)
            if self._session_id is not None:
                self._start_due_vectors()  # the watcher does not visit sessions
        if self._session_id is not None and self.workspace is not None:
            await asyncio.to_thread(touch_session, self.workspace, self._session_id)

    async def search(self, query: str, k: int = 8, filters: SearchFilters | None = None) -> list[Hit]:
        """Search every available layer (or ``filters.layers``) and merge: score × :data:`LAYER_BOOST`,
        identical passages kept once (nearest layer), best first; then the reranker, if any."""
        if k <= 0 or not query.strip():
            return []
        await self._before_read()
        per_layer = max(2 * k, RERANK_CANDIDATES) if self.reranker is not None else k
        order = {layer: i for i, layer in enumerate(KB_LAYERS_NEAREST_FIRST)}
        merged: dict[str, Hit] = {}
        for layer in self.layers():
            if filters is not None and filters.layers is not None and layer not in filters.layers:
                continue
            for hit in await self.retriever(layer).search(query, per_layer, filters):
                boosted = hit.model_copy(update={"score": hit.score * LAYER_BOOST[layer]})
                key = hashlib.sha256(" ".join(hit.text.split()).encode("utf-8")).hexdigest()
                current = merged.get(key)
                if current is None or (boosted.score, -order[layer]) > (current.score, -order[current.layer]):
                    merged[key] = boosted
        ranked = sorted(merged.values(), key=lambda h: (-h.score, order[h.layer], h.chunk_id))
        if self.reranker is not None and ranked:
            ranked = await self._rerank(query, ranked[:per_layer])
        return ranked[:k]

    async def _rerank(self, query: str, hits: list[Hit]) -> list[Hit]:
        """``hits`` reordered by the reranker (stable for ties); the fused order when it fails."""
        assert self.reranker is not None
        try:
            scores = [
                float(x) for x in await self.reranker.rerank(query, [h.text[:RERANK_MAX_CHARS] for h in hits])
            ]
            if len(scores) != len(hits):
                raise ValueError(f"{len(scores)} scores for {len(hits)} passages")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if isinstance(exc, BudgetExceeded) and in_durable_job():
                raise
            log.warning("reranker unavailable (%s); keeping the fused order", exc)
            return hits
        safe = [x if math.isfinite(x) else -math.inf for x in scores]
        order = sorted(range(len(hits)), key=lambda i: (-safe[i], i))
        return [
            hits[i].model_copy(
                update={
                    "rerank_score": scores[i] if math.isfinite(scores[i]) else None,
                    "matched_by": [*hits[i].matched_by, "rerank"],
                }
            )
            for i in order
        ]

    async def grep(
        self,
        text: str,
        *,
        case_sensitive: bool = False,
        limit: int = 20,
        filters: SearchFilters | None = None,
    ) -> list[Hit]:
        """Passages that contain ``text`` literally (whitespace-insensitive, no regular expressions),
        nearest layer first, then by file and position (:meth:`LanceRetriever.grep`)."""
        if limit <= 0 or not text.strip():
            return []
        await self._before_read()
        out: list[Hit] = []
        for layer in self.layers():
            if filters is not None and filters.layers is not None and layer not in filters.layers:
                continue
            out.extend(
                await self.retriever(layer).grep(
                    text, case_sensitive=case_sensitive, limit=limit - len(out), filters=filters
                )
            )
            if len(out) >= limit:
                break
        return out[:limit]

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
        if not self.workspace.paths.orange_toml.is_file():
            return False
        return write_kb_lock(self.workspace.paths.kb_lock, self.lock(problems))

    def _maybe_write_lock(self, problems: list[KbProblem] | None = None) -> bool:
        """Best effort: the operation that called it already succeeded (index updated, event
        committed), so a lock failure is logged and reported, never raised."""
        if self.workspace is None or self.workspace.read_only or self.workspace.closed:
            return False  # closed: the workspace may be rolled back meanwhile; its reopened instance writes it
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
        if ws is None or ws.read_only or not ws.paths.orange_toml.is_file():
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
