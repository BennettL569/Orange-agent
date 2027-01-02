"""Errors of the writing package export and of paper projects (codes ``papers.*``, messages
``errors.papers.*``)."""

from __future__ import annotations

from orange_core.errors import ConflictError, NotFoundError, OrangeError, ValidationFailed
from orange_core.pdftext.errors import PdfUnreadable  # the same class (shared with the knowledge base)

__all__ = [
    "AiAuthorForbidden",
    "AiTextProhibited",
    "AiUseInvalid",
    "AnonymousCopyFailed",
    "BuildDirInvalid",
    "BuildRunning",
    "CiteSupportAlreadyRunning",
    "ExternalReviewInWorkspace",
    "ExternalReviewRemote",
    "FigureInputsInvalid",
    "FormatNothingToAccept",
    "GeneratedFigureForbidden",
    "OutlineNotPending",
    "PackDestinationExists",
    "PackDestinationInvalid",
    "PackNoPoints",
    "PackNotFound",
    "PackTooManyPoints",
    "PackWriteFailed",
    "PandocNotFound",
    "PaperConfigInvalid",
    "PaperFileLink",
    "PaperFilesFailed",
    "PaperLanguageUnsupported",
    "PaperNotFound",
    "PaperPrefixInvalid",
    "PaperSourceUnreadable",
    "PdfUnreadable",
    "ReferenceProposalClosed",
    "ReferenceProposalNotFound",
    "ReviewAlreadyRunning",
    "ReviewItemNotFound",
    "ReviewNotFound",
    "ReviewNothingToAccept",
    "SectionInvalid",
    "TemplateBusy",
    "TemplateChooseSample",
    "TemplateClassMissing",
    "TemplateExists",
    "TemplateFileType",
    "TemplateInvalid",
    "TemplateLanguageMismatch",
    "TemplateNoSample",
    "TemplateNotFound",
    "TemplateNotReady",
    "TemplateSampleUnusable",
    "TemplateTooLarge",
    "TemplateUnsafe",
    "TexEngineNotFound",
    "TomlNotEditable",
    "VenueProfileMissing",
    "WordOptionInvalid",
    "WordRunning",
    "WritingAlreadyRunning",
]


class PackNoPoints(ValidationFailed):
    """A writing package needs at least one research point."""

    code = "papers.no_points"


class PackTooManyPoints(ValidationFailed):
    """More points than one package takes (``details.max``)."""

    code = "papers.too_many_points"


class PackDestinationInvalid(ValidationFailed):
    """The destination cannot be used. ``details.reason``: ``not_absolute``, ``internal`` (inside the
    workspace's ``.orange``, ``.orange-cache`` or ``.git``), ``parent_missing``, ``not_a_directory``."""

    code = "papers.destination_invalid"


class PackDestinationExists(ConflictError):
    """Something already exists at the destination (Orange never overwrites it)."""

    code = "papers.destination_exists"


class PackWriteFailed(OrangeError):
    """Writing the package failed (disk full, permissions …); nothing partial is left behind."""

    code = "papers.write_failed"
    http_status = 507


class PackNotFound(NotFoundError):
    """No writing package of that name in ``papers/packs/``."""

    code = "papers.pack_not_found"


# ============================================================================================
# paper projects (docs/dev/WRITING.md)
# ============================================================================================


class PaperNotFound(NotFoundError):
    """No paper with that id (``details.paper``)."""

    code = "papers.not_found"


class PaperConfigInvalid(ValidationFailed):
    """``paper.toml`` cannot be read or does not validate (``details``: ``path``, ``errors``:
    ``[{loc, msg}]``)."""

    code = "papers.config_invalid"


class AiAuthorForbidden(ValidationFailed):
    """Orange and language models can never be authors (plan D11c; ``details``: ``name``,
    ``reason``: ``orange``, ``ai_system``, ``model_ref``, ``digits``)."""

    code = "papers.ai_author_forbidden"


class PaperLanguageUnsupported(ValidationFailed):
    """Orange has templates for ``en`` and ``zh-CN`` (``details.language``)."""

    code = "papers.language_unsupported"


class PaperPrefixInvalid(ValidationFailed):
    """A paper id prefix is 1–3 letters that no other entity uses (``details.prefix``)."""

    code = "papers.prefix_invalid"


class TemplateNotFound(NotFoundError):
    """No paper template with that id, or none that the user can change (``details``: ``template``; ``layer``, where the
    one of this id is: ``builtin``, ``project``, ``user`` for one made by hand, else ``none``)."""

    code = "papers.template_not_found"


class TemplateInvalid(ValidationFailed):
    """A template folder is broken (``details``: ``template``, ``reason``)."""

    code = "papers.template_invalid"


class TemplateLanguageMismatch(ValidationFailed):
    """The template does not support the paper's language (``details``: ``template``, ``language``,
    ``languages``)."""

    code = "papers.template_language"


class TemplateNotReady(ValidationFailed):
    """The sample of an imported template does not build yet (``details``: ``template``, ``reason``: ``failed``, or
    ``changed``: its files were changed after the last trial)."""

    code = "papers.template_not_ready"


# --- adding an official template (papers/templatestore.py)


class TemplateBusy(ConflictError):
    """Another Orange process is changing the user's template folder (``details``: ``file``: its lock)."""

    code = "papers.template_busy"


class TemplateFileType(ValidationFailed):
    """Not a zip or a folder with a LaTeX template (``details``: ``file``, ``kind``: ``word``, ``word_old``, ``caj``,
    ``archive``, ``damaged``, ``missing``, ``other``)."""

    code = "papers.template_file_type"


class TemplateUnsafe(ValidationFailed):
    """A member of the archive could land outside its folder (``details``: ``member``, ``reason``: as
    ``import.unsafe_member``)."""

    code = "papers.template_unsafe"


class TemplateTooLarge(ValidationFailed):
    """``details``: ``kind`` (``members``, ``size``, ``file``), ``limit`` (a number, or megabytes), ``file``."""

    code = "papers.template_too_large"


class TemplateNoSample(ValidationFailed):
    """No ``.tex`` file with ``\\documentclass`` and ``\\begin{document}``: Orange reads the sample paper."""

    code = "papers.template_no_sample"


class TemplateSampleUnusable(ValidationFailed):
    """Orange can build none of the samples (``details``: ``file``, ``reason``: ``biblatex``, ``lualatex``, and
    ``candidates`` as in :class:`TemplateChooseSample`)."""

    code = "papers.template_sample_unusable"


class TemplateChooseSample(ConflictError):
    """The archive has several sample papers (``details.candidates``: ``[{file, class, bibliography, anonymous,
    usable, reason}]``, the proposed one first): ask again with one of them."""

    code = "papers.template_choose_sample"


class TemplateExists(ConflictError):
    """A template of that id is there (``details``: ``template``, ``layer``, ``papers``: those of this project that
    use it). Only one in the user's own folder can be replaced."""

    code = "papers.template_exists"


class TemplateClassMissing(ValidationFailed):
    """The document class is neither among the files nor in TeX Live (``details``: ``class``, ``reason``: ``missing``,
    ``installer``: only its ``.dtx`` / ``.ins`` is there, ``name``: the name of its file cannot be used)."""

    code = "papers.template_class_missing"


class TomlNotEditable(ValidationFailed):
    """``paper.toml`` (``details.file``) has a form in which Orange cannot change this one key (``line``,
    ``action``: ``set`` or ``remove``): the file is left as it is."""

    code = "papers.toml_not_editable"


class TexEngineNotFound(OrangeError):
    """No usable TeX engine (``details.tried``: what was looked for, ``details.engine``: what was asked)."""

    code = "papers.tex_not_found"
    http_status = 424


class BuildRunning(ConflictError):
    """Another build of the same paper is running."""

    code = "papers.build_running"


class AnonymousCopyFailed(ConflictError):
    """The copy without the author names, whose text the self-check sends to the models, was not built
    (``details.detail``: the first error, or that the sources changed since the last build)."""

    code = "papers.anonymous_copy_failed"


class PandocNotFound(OrangeError):
    """Pandoc is missing, older than 3.1, or built without Lua (``details.reason``)."""

    code = "papers.pandoc_not_found"
    http_status = 424


class WordOptionInvalid(ValidationFailed):
    """A CSL style or reference DOCX option is unusable (``details.field`` / ``details.reason``)."""

    code = "papers.word_option_invalid"


class WordRunning(ConflictError):
    """Another Word export of the same paper is running."""

    code = "papers.word_running"


class BuildDirInvalid(ValidationFailed):
    """``build/`` of the paper is a link or not a folder; Orange does not build through it."""

    code = "papers.build_dir_invalid"


class PaperFilesFailed(OrangeError):
    """Writing the paper's files failed (``details.reason``: ``no_space`` or ``write_failed``)."""

    code = "papers.files_failed"
    http_status = 507


class SectionInvalid(ValidationFailed):
    """Not a section name of the paper (``details.section``)."""

    code = "papers.section_invalid"


class PaperFileLink(ValidationFailed):
    """A file of the paper folder is a link, or its real path lies outside the paper folder (a linked
    parent folder): Orange never reads through it, writes through it or replaces it
    (:mod:`orange_core.papers.files`; ``details.file``: the paper-relative path, ``details.paper``,
    ``details.reason = "link"``)."""

    code = "papers.file_link"


class PaperSourceUnreadable(ValidationFailed):
    """A body file of the paper cannot be read (``details.file``: paper-relative path,
    ``details.reason``: ``not_utf8``, ``file_too_large`` or ``file_link``, ``details.paper``)."""

    code = "papers.source_unreadable"


class AiUseInvalid(ValidationFailed):
    """An AI-use ledger entry is incomplete (``details.reason``)."""

    code = "papers.ai_use_invalid"


class FigureInputsInvalid(ValidationFailed):
    """A figure drawn by code must name the ledger entries or runs it shows, and they must exist and
    not be void (``details.reason``: ``no_ledger_link``, ``unknown_run``, ``void_run``,
    ``unknown_entry``; ``details.figure``)."""

    code = "papers.figure_inputs_invalid"


class GeneratedFigureForbidden(ValidationFailed):
    """Research figures may never be produced by generative models (plan D11c); figures come from
    code over the ledger only."""

    code = "papers.generated_figure_forbidden"


class WritingAlreadyRunning(ConflictError):
    """A writing job of this paper is still active (``details.job_id``, ``details.paper``)."""

    code = "papers.writing_running"


class VenueProfileMissing(ValidationFailed):
    code = "papers.venue_profile_missing"


class AiTextProhibited(ValidationFailed):
    """The target venue's AI-use policy prohibits AI-generated text (``ai_policy.ai_text_allowed =
    false``): Orange does not write the paper's text for it (``details.venue``)."""

    code = "papers.ai_text_prohibited"


class ReferenceProposalNotFound(NotFoundError):
    """No such proposed reference (``details.proposal``), or no such candidate of it
    (``details.candidate``)."""

    code = "papers.reference_proposal_not_found"


class ReferenceProposalClosed(ConflictError):
    """The proposed reference was already accepted or dismissed (``details.status``)."""

    code = "papers.reference_proposal_closed"


class OutlineNotPending(ConflictError):
    """There is no outline waiting for confirmation (``details.status``)."""

    code = "papers.outline_not_pending"


# --- the review stage (docs/dev/WRITING.md part 3) ------------------------------------------------


class ReviewAlreadyRunning(ConflictError):
    """A review job of this paper is still active (``details.job_id``, ``details.paper``)."""

    code = "papers.review_running"


class CiteSupportAlreadyRunning(ConflictError):
    """A citation support check job of this paper is still active (``details.job_id``, ``details.paper``)."""

    code = "papers.cite_support_running"


class ReviewNotFound(NotFoundError):
    """No such review round of the paper (``details.round``; ``0``: the paper was never reviewed)."""

    code = "papers.review_not_found"


class ReviewItemNotFound(NotFoundError):
    """An item id that is not an open blocker of the latest review round (``details.item``)."""

    code = "papers.review_item_not_found"


class ReviewNothingToAccept(ConflictError):
    """The latest review round has no open blocker to accept (``details.round``)."""

    code = "papers.review_nothing_to_accept"


class FormatNothingToAccept(ConflictError):
    """A gate about the author names that is not open now (``details``: ``gate``, ``reason``: ``not_open``)."""

    code = "papers.format_nothing_to_accept"


class ExternalReviewRemote(ConflictError):
    """Reviewing someone else's manuscript with a model that does not run on this computer or the
    user's own server, without the user's confirmation for this run (plan §5.12: IEEE, Springer
    Nature and others forbid uploading manuscripts under review to AI services that do not comply).
    ``details.models``: the remote models, ``details.roles``: ``[{role, model, locality}]``."""

    code = "papers.external_review_remote"


class ExternalReviewInWorkspace(ConflictError):
    """The results of a review of someone else's manuscript would go into a workspace (the current one or
    a registered one): its snapshots would commit the confidential manuscript's text into the workspace's
    git history. ``details.path``: the folder, ``details.workspace``: the workspace root."""

    code = "papers.external_review_in_workspace"
