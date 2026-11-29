"""Papers (plan §5.11–§5.13).

* The writing package export (plan M1a node 2): :func:`build_writing_pack` / :func:`export_writing_pack`
  build a versioned bundle of research points, verified references, linked evidence and the target's
  requirements (``docs/dev/WRITING-PACK.md``).
* Paper projects (``docs/dev/WRITING.md``): ``papers/<ID>-<venue-slug>/`` with ``paper.toml``
  (:class:`PaperToml`), the ``papers`` slice and its state machine (:mod:`~orange_core.papers.states`),
  ``orange-values.tex`` from the ledger (:mod:`~orange_core.papers.values`), ``lint-numbers``
  (:mod:`~orange_core.papers.lint`), the citation gate (:mod:`~orange_core.papers.cite`), the LaTeX
  sanitizer (:mod:`~orange_core.papers.sanitize`), templates, the safe TeX build
  (:mod:`~orange_core.papers.build`, :mod:`~orange_core.papers.engine`) and the AI-use ledger with
  the disclosure statement (:mod:`~orange_core.papers.aiuse`) — all through :class:`PaperService`.
* The writing job (:mod:`~orange_core.papers.writing`, part 2) and the review stage (part 3): the
  pre-submission self-check job (:mod:`~orange_core.papers.reviewing`) on the PDF's visible text
  (:mod:`~orange_core.papers.visible`), the evidence checks of :mod:`~orange_core.papers.review`, and the
  review of someone else's manuscript (:mod:`~orange_core.papers.review_external`).
"""

from __future__ import annotations

from orange_core.papers.errors import (
    AiAuthorForbidden,
    AiUseInvalid,
    BuildDirInvalid,
    BuildRunning,
    GeneratedFigureForbidden,
    PackDestinationExists,
    PackDestinationInvalid,
    PackNoPoints,
    PackNotFound,
    PackTooManyPoints,
    PackWriteFailed,
    PaperConfigInvalid,
    PaperFilesFailed,
    PaperLanguageUnsupported,
    PaperNotFound,
    PaperPrefixInvalid,
    SectionInvalid,
    TemplateInvalid,
    TemplateLanguageMismatch,
    TemplateNotFound,
    TexEngineNotFound,
)
from orange_core.papers.manifest import PACK_FORMAT, PACK_VERSION, PackManifest
from orange_core.papers.model import (
    PAPER_PREFIX,
    Paper,
    PaperAuthor,
    PaperToml,
    PaperType,
    ai_author_reason,
    normalize_paper_id,
)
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
from orange_core.papers.service import BUILD_GITIGNORE_LINE, PaperService
from orange_core.papers.states import InvalidPaperTransition, PaperAction, PaperStatus

__all__ = [
    "BUILD_GITIGNORE_LINE",
    "MAX_POINTS",
    "PACKS_GITIGNORE_LINE",
    "PACK_FORMAT",
    "PACK_VERSION",
    "PAPER_PREFIX",
    "VERIFIED_STATUSES",
    "AiAuthorForbidden",
    "AiUseInvalid",
    "BuildDirInvalid",
    "BuildRunning",
    "GeneratedFigureForbidden",
    "InvalidPaperTransition",
    "PackDestinationExists",
    "PackDestinationInvalid",
    "PackManifest",
    "PackNoPoints",
    "PackNotFound",
    "PackTooManyPoints",
    "PackWriteFailed",
    "PackWriteResult",
    "Paper",
    "PaperAction",
    "PaperAuthor",
    "PaperConfigInvalid",
    "PaperFilesFailed",
    "PaperLanguageUnsupported",
    "PaperNotFound",
    "PaperPrefixInvalid",
    "PaperService",
    "PaperStatus",
    "PaperToml",
    "PaperType",
    "SectionInvalid",
    "TemplateInvalid",
    "TemplateLanguageMismatch",
    "TemplateNotFound",
    "TexEngineNotFound",
    "WritingPack",
    "ai_author_reason",
    "build_writing_pack",
    "default_pack_name",
    "export_writing_pack",
    "find_pack",
    "normalize_paper_id",
    "packs_dir",
    "resolve_destination",
    "warning_text",
    "write_pack",
]
