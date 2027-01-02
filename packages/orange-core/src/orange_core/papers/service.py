"""PaperService — paper projects of one workspace (``docs/dev/WRITING.md``).

::

    svc = PaperService(ws)
    paper = svc.create(title="Graph transfer for molecules", type="empirical", points=["P0007"],
                       venue="venue/neurips", authors=[{"name": "Ada Lovelace"}], actor=Actor.user("cli"))
    svc.values(paper.id)          # orange-values.tex from the ledger
    svc.lint_numbers(paper.id)    # numbers not written as \\ov{}
    svc.cite_check(paper.id)      # the citation gate (+ library.bib)
    svc.build(paper.id)           # sanitize, gate, figures, disclosure, TeX
    svc.mark(paper.id, "mark_submittable")   # only when every gate passes

``paper.toml`` is the authority for a paper's metadata and is read (and validated) on every
operation; when it changed since the last read, a ``paper.updated`` event records the change. The
status lives in the event log and only changes through :mod:`~orange_core.papers.states`.

A submittable paper stays submittable only for the sources that passed the gates: ``mark_submittable``
records their fingerprint, a build of changed sources moves the paper back to ``revising`` (reason
``sources_changed``), and :meth:`PaperService.detail` lists the gates a submittable paper fails now.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import logging
import math
import os
import re
import shutil
import stat
import tempfile
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import filelock
from pydantic import ValidationError

from orange_core.clock import utcnow
from orange_core.config import ConfigError, read_toml
from orange_core.errors import OrangeError
from orange_core.events import Actor, NewEvent
from orange_core.experiments.errors import RunNotCitable
from orange_core.experiments.model import RunMark
from orange_core.experiments.service import ExperimentService
from orange_core.ids import new_id
from orange_core.literature.library import Library
from orange_core.papers import aiuse, anonymity, layout, templatestore
from orange_core.papers import events as pevents
from orange_core.papers import files as paper_files
from orange_core.papers.build import (
    BUILD_DIR,
    DEFAULT_SOURCE_DATE_EPOCH,
    BuildResult,
    Prepared,
    body_files,
    compile_build,
    materialize,
    prepare,
    refused,
    uncounted_sections,
)
from orange_core.papers.cite import BIB_FILE, CiteReport, check_citations, render_bib
from orange_core.papers.engine import DEFAULT_TIMEOUT_S, discover_engine
from orange_core.papers.errors import (
    AiAuthorForbidden,
    AiUseInvalid,
    AnonymousCopyFailed,
    BuildRunning,
    FormatNothingToAccept,
    GeneratedFigureForbidden,
    PaperConfigInvalid,
    PaperFileLink,
    PaperFilesFailed,
    PaperLanguageUnsupported,
    PaperNotFound,
    PaperPrefixInvalid,
    PaperSourceUnreadable,
    SectionInvalid,
    TemplateInvalid,
    TemplateLanguageMismatch,
    TemplateNotFound,
    TemplateNotReady,
    WordRunning,
)
from orange_core.papers.figures import CHART_TEXT_PT, CHART_WIDTHS_MM, FigureInputs
from orange_core.papers.lint import LintReport, lint_files
from orange_core.papers.model import (
    DEFAULT_SECTIONS,
    PAPER_PREFIX,
    BuildRecord,
    FormatSettings,
    LayoutFacts,
    LayoutIssue,
    Paper,
    PaperAuthor,
    PaperToml,
    PaperType,
    check_prefix,
    normalize_paper_id,
    normalize_paper_language,
)
from orange_core.papers.sanitize import SanitizeReport, sanitize_paper
from orange_core.papers.scaffold import outline_md, paper_toml_text, section_file, section_title
from orange_core.papers.states import (
    USER_ACTIONS,
    InvalidPaperTransition,
    PaperAction,
    PaperStatus,
    plan_transition,
)
from orange_core.papers.templatefiles import Source
from orange_core.papers.templates import (
    DEFAULT_TEMPLATES,
    Template,
    default_template_id,
    get_template,
    list_templates,
    not_yours,
    set_venues,
    venue_templates,
)
from orange_core.papers.texscan import code_view
from orange_core.papers.tomledit import set_value
from orange_core.papers.values import (
    VALUES_FILE,
    VALUES_JSON,
    ValuesResult,
    collect_values,
    render_values_json,
    render_values_tex,
)
from orange_core.papers.visible import blocking_pieces
from orange_core.papers.word import WordResult, find_pandoc, read_reference_doc, resolve_csl
from orange_core.papers.word import export as run_word_export
from orange_core.paths import home_paths
from orange_core.workspace import PAPER_BUILD_GITIGNORE_LINE, PAPER_EXPORT_GITIGNORE_LINE

if TYPE_CHECKING:
    from orange_core.venues.loader import VenueRegistry
    from orange_core.venues.schema import AiPolicy, VenueProfile
    from orange_core.workspace import Workspace

__all__ = ["BUILD_GITIGNORE_LINE", "EXPORT_GITIGNORE_LINE", "OUTLINE_STAGE_PREFIX", "REPORTS_DIR", "PaperService", "outline_question"]

log = logging.getLogger(__name__)

BUILD_GITIGNORE_LINE = PAPER_BUILD_GITIGNORE_LINE
EXPORT_GITIGNORE_LINE = PAPER_EXPORT_GITIGNORE_LINE
TOML_FILE = "paper.toml"
OUTLINE_FILE = "outline.md"
#: The folder of a paper with the reports of its writing and review jobs (``reports/<job>.md``).
REPORTS_DIR = "reports"
_ACTION_ALIASES = {
    "submittable": PaperAction.MARK_SUBMITTABLE,
    "confirm-outline": PaperAction.CONFIRM_OUTLINE,
    "mark-submittable": PaperAction.MARK_SUBMITTABLE,
}


def parse_action(action: str | PaperAction) -> PaperAction | None:
    """The paper action ``action`` names (``mark_submittable``, ``mark-submittable``, ``submittable`` …,
    surrounding spaces ignored); ``None`` when it names none."""
    raw = str(getattr(action, "value", action)).strip()
    act = _ACTION_ALIASES.get(raw) or _ACTION_ALIASES.get(raw.replace("_", "-"))
    if act is None:
        try:
            act = PaperAction(raw.replace("-", "_"))
        except ValueError:
            act = None
    return act


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _least_width_mm(spec: Path) -> int:
    """How narrow Orange can draw a chart, from its ``.chart.json``; one of an older Orange does not say it."""
    try:
        least = json.loads(spec.read_bytes())["least_width_mm"]
    except (OSError, ValueError, LookupError, TypeError):
        least = None
    return min(max(least, CHART_WIDTHS_MM[0]), CHART_WIDTHS_MM[1]) if isinstance(least, int) else CHART_WIDTHS_MM[0]


def _inside(path: Path, folder: Path) -> bool:
    """Real-path containment (a linked parent folder cannot lead outside the paper)."""
    try:
        return path.resolve().is_relative_to(folder.resolve())
    except OSError:
        return False


def _issue_summaries(result: BuildResult | WordResult) -> list[dict[str, Any]]:
    """The first errors, then the first warnings of a build, shortened for ``paper.built``."""
    from orange_core.papers.model import BUILD_ISSUES_KEPT

    out: list[dict[str, Any]] = []
    for issue in [*result.errors[:BUILD_ISSUES_KEPT], *result.warnings[:BUILD_ISSUES_KEPT]]:
        data = issue.model_dump(mode="json", exclude_none=True)
        if isinstance(data.get("message"), str):
            data["message"] = data["message"][:500]
        for key in ("token", "detail", "key"):
            if isinstance(data.get(key), str):
                data[key] = data[key][:200]
        out.append(data)
    return out


def _source_date_epoch(paper: Paper) -> int:
    """The fixed time of the paper's builds (``SOURCE_DATE_EPOCH``): when the paper was created —
    recorded in ``paper.created``, the same for every build, never the clock of the build."""
    if paper.created_at is None:
        return DEFAULT_SOURCE_DATE_EPOCH
    return max(0, int(paper.created_at.timestamp()))


_TEMPLATE_ERRORS = (TemplateNotFound, TemplateInvalid, TemplateLanguageMismatch, TemplateNotReady)


def _template_gate(exc: OrangeError) -> dict[str, Any]:
    """The gate of a paper whose template cannot be used (``problem``: the details of :class:`TemplateInvalid` or
    :class:`TemplateNotReady`)."""
    gate: dict[str, Any] = {"gate": exc.code.removeprefix("papers."), "items": [str(exc.details.get("template") or "")]}
    if isinstance(exc, TemplateNotFound):
        gate["gate"] = "template_missing"
    elif isinstance(exc, TemplateLanguageMismatch):
        gate["detail"] = str(exc.details["language"])
    else:
        gate["problem"] = {k: v for k, v in exc.details.items() if k != "template"}
    return gate


#: Fields of a recorded build that are no fact about the build's output (how long it took, when).
_BUILD_TIMING = frozenset({"duration_ms", "at"})


def _same_build(last: BuildRecord | None, data: Mapping[str, Any]) -> bool:
    """Whether ``last`` records the build ``data`` describes: the same outcome, issues, PDF (SHA-256)
    and sources; only the time it took may differ."""
    new = pevents.build_record(dict(data))
    if last is None or new is None:
        return False
    return last.model_dump(mode="json", exclude=set(_BUILD_TIMING)) == new.model_dump(
        mode="json", exclude=set(_BUILD_TIMING)
    )


def _same_word(last: Any, data: Mapping[str, Any]) -> bool:
    """Whether ``last`` is the same Word output and diagnostics, apart from elapsed time."""
    new = pevents.word_record(dict(data))
    if last is None or new is None:
        return False
    return last.model_dump(mode="json", exclude={"duration_ms", "at"}) == new.model_dump(
        mode="json", exclude={"duration_ms", "at"}
    )


def _venue_slug(venue: str | None) -> str:
    if not venue:
        return ""
    tail = venue.rsplit("/", 1)[-1].casefold()
    return "-".join(re.findall(r"[a-z0-9]+", tail))[:40].strip("-")


def _validation_error(exc: ValidationError, path: str) -> Exception:
    errors = [
        {"loc": ".".join(str(p) for p in e["loc"]), "msg": e["msg"]} for e in exc.errors(include_url=False)
    ]
    for err in errors:
        m = re.search(r"ai_author:(\w+): '(.*)' is not a human author", err["msg"])
        if m:
            return AiAuthorForbidden(
                f"{m.group(2)} cannot be an author: Orange and language models are never authors",
                details={"name": m.group(2), "reason": m.group(1), "path": path},
            )
    summary = "; ".join(f"{e['loc']}: {e['msg']}" for e in errors)
    return PaperConfigInvalid(f"{path}: {summary}", details={"path": path, "errors": errors})


class PaperService:
    """Paper projects of one workspace. Reads take no lock; writes run in a transaction."""

    def __init__(self, ws: Workspace, *, venues: VenueRegistry | None = None) -> None:
        self.ws = ws
        self._venues = venues

    # --- helpers -------------------------------------------------------------------------------
    @property
    def venues(self) -> VenueRegistry:
        if self._venues is None:
            from orange_core.venues.loader import VenueRegistry

            self._venues = VenueRegistry.for_workspace(self.ws)
        return self._venues

    def _state(self) -> pevents.PapersState:
        return self.ws.state.papers

    def _lock(self, paper_id: str, *, timeout: float, purpose: str = "build") -> filelock.FileLock:
        """Per-paper file lock (``build``: one build at a time; ``ai-use``: appends to the ledger)."""
        path = self.ws.paths.cache_dir / "locks" / f"paper-{paper_id}-{purpose}.lock"
        path.parent.mkdir(parents=True, exist_ok=True)
        return filelock.FileLock(str(path), timeout=timeout)

    # --- reads ---------------------------------------------------------------------------------
    def _with_toml(self, paper: Paper) -> Paper:
        """Overlay the settings from ``paper.toml`` onto ``paper`` without recording anything;
        returns ``paper`` as recorded when ``paper.toml`` cannot be read or is invalid."""
        try:
            toml, _ = self._load_toml(paper)
        except OrangeError:
            return paper
        return pevents.overlay_metadata(paper, toml)

    def list(self, *, include_archived: bool = False) -> list[Paper]:
        papers = sorted(tuple(self._state().values()), key=lambda p: p.id)
        if not include_archived:
            papers = [p for p in papers if p.status != PaperStatus.ARCHIVED]
        return [self._with_toml(p) for p in papers]

    def get(self, paper_id: str) -> Paper:
        key = normalize_paper_id(paper_id)
        paper = self._state().get(key or "")
        if paper is None:
            raise PaperNotFound(f"paper {paper_id!r} does not exist", details={"paper": paper_id})
        return paper

    def paper_dir(self, paper: Paper) -> Path:
        return self.ws.paths.resolve_inside(paper.dir)

    def _load_toml(self, paper: Paper) -> tuple[PaperToml, str]:
        """Read and validate ``paper.toml`` of ``paper``, returning ``(toml, sha256)`` without syncing."""
        path = self.paper_dir(paper) / TOML_FILE
        rel = f"{paper.dir}/{TOML_FILE}"
        try:
            raw = path.read_bytes()
            data = read_toml(path)
        except (OSError, ConfigError) as exc:
            raise PaperConfigInvalid(
                f"cannot read {rel}: {getattr(exc, 'message', exc)}", details={"path": rel, "errors": []}
            ) from exc
        try:
            toml = PaperToml.model_validate(data)
        except ValidationError as exc:
            raise _validation_error(exc, rel) from exc
        if toml.id != paper.id:
            raise PaperConfigInvalid(
                f"{rel}: id {toml.id} does not match the paper {paper.id}",
                details={"path": rel, "errors": [{"loc": "id", "msg": f"must be {paper.id}"}]},
            )
        return toml, _sha(raw)

    def read_toml(self, paper_id: str, *, actor: Actor | None = None, sync: bool = True) -> PaperToml:
        """``paper.toml`` of the paper, validated; records ``paper.updated`` when it changed."""
        paper = self.get(paper_id)
        toml, digest = self._load_toml(paper)
        if sync and digest != paper.toml_sha256:
            self._sync(paper, toml, digest, actor)
        return toml

    @staticmethod
    def _changed_toml_keys(paper: Paper, meta: Mapping[str, Any]) -> list[str]:
        """Keys of ``paper.toml`` whose value differs from the projected ``paper``. A setting that the
        paper's earlier events did not record cannot be compared and is not named; the exception is the
        rewrite declaration, which no earlier event of such a paper can have held."""
        current: dict[str, Any] = {
            "title": paper.title,
            "type": paper.type.value,
            "paper_language": paper.paper_language,
            "venue": paper.venue,
            "template": paper.template,
            "points": list(paper.points),
            "experiments": list(paper.experiments),
            "runs": list(paper.runs),
            "authors": paper.authors,
        }
        for key in ("keywords", "sections", "appendix"):
            value = getattr(paper, key)
            if value is not None:
                current[key] = list(value)
        if paper.values is not None:
            current["values"] = paper.values
        changed = {key for key, prev in current.items() if meta.get(key) != prev}
        if paper.authors_sha256 is not None and paper.authors_sha256 != meta.get("authors_sha256"):
            changed.add("authors")
        if paper.review is not None:
            changed |= {f"review.{k}" for k, v in meta["review"].items() if paper.review.get(k) != v}
        settings, before = meta.get("format") or {}, paper.format or {}
        changed |= {f"format.{k}" for k in {*settings, *before} if settings.get(k) != before.get(k)}
        disclosure = paper.disclosure
        if disclosure is None:
            disclosure = {"statement": meta["disclosure"]["statement"]}
        changed |= {f"disclosure.{k}" for k, v in meta["disclosure"].items() if disclosure.get(k) != v}
        return sorted(changed)

    def _updated_event(self, paper: Paper, toml: PaperToml, digest: str, actor: Actor | None) -> NewEvent:
        meta = pevents.metadata_data(toml)
        changed = self._changed_toml_keys(paper, meta)
        return NewEvent(
            type=pevents.PAPER_UPDATED,
            actor=actor or Actor.user(),
            subject=paper.id,
            data={**meta, "changed": changed, "toml_sha256": digest},
        )

    def _sync(self, paper: Paper, toml: PaperToml, digest: str, actor: Actor | None) -> None:
        try:
            with self.ws.transaction():
                fresh = self.get(paper.id)
                if fresh.toml_sha256 == digest:
                    return
                self.ws.commit(self._updated_event(fresh, toml, digest, actor))
        except Exception as exc:  # a read-only workspace still reads
            log.debug("paper %s: paper.toml change not recorded: %s", paper.id, exc)

    # --- venue, template and page limit ---------------------------------------------------------
    def set_format(
        self,
        paper_id: str,
        changes: Mapping[str, str | int | None],
        *,
        toml_sha256: str | None = None,
        actor: Actor | None = None,
    ) -> Paper:
        """Change ``venue``, ``template``, ``page_limit``, ``page_limit_counts``, ``short_title`` and ``names`` in
        ``paper.toml`` (those in ``changes``; ``None`` removes one), every other byte stays. ``toml_sha256``: the file the
        client saw; a changed one is a conflict. The paper's text is not touched, so a self-check that stood before stands
        after a new template, limit, short title or choice about the names too; not after a new venue: the reviewers read
        the paper for the old one."""
        from orange_core.errors import ConflictError, ValidationFailed

        paper = self.get(paper_id)
        plan_transition(paper.status, PaperAction.BUILD)  # the same cancelled / archived refusal as a build
        changes = dict(changes)
        if "venue" in changes:
            changes["venue"] = self._check_venue(changes["venue"])  # type: ignore[arg-type]
        folder = self.paper_dir(paper)
        path = folder / TOML_FILE
        with self.ws.transaction():
            paper = self.get(paper.id)
            before, digest = self._load_toml(paper)
            if toml_sha256 is not None and toml_sha256 != digest:
                raise ConflictError(
                    f"paper.toml of {paper.id} changed since it was read",
                    details={"paper": paper.id, "expected_sha256": toml_sha256, "sha256": digest},
                )
            if "template" in changes and changes["template"] is not None:
                get_template(self.ws, str(changes["template"]), language=before.paper_language).check_ready()
            if "short_title" in changes:
                changes["short_title"] = " ".join(str(changes["short_title"] or "").split()) or None
            if changes.get("names") == "auto":  # as without the key
                changes["names"] = None
            if {"page_limit", "page_limit_counts"} & set(changes):
                # the two are written and removed together: a limit says what it counts
                changes.setdefault("page_limit", before.format.page_limit)
                if changes["page_limit"] is None and changes.get("page_limit_counts"):
                    raise ValidationFailed("page_limit_counts needs a page_limit of the paper's own")
                wanted = before
                if (venue := changes.get("venue", before.venue)) != before.venue:  # it counts in its own way
                    wanted = before.model_copy(update={"venue": venue, "format": FormatSettings()})
                counts = changes.get("page_limit_counts") or wanted.format.page_limit_counts or self.page_limit(wanted).counts
                changes["page_limit_counts"] = (counts or "main_text") if changes["page_limit"] is not None else None
            raw = paper_files.read_bytes(folder, path, paper=paper.id)
            text = raw.decode("utf-8")
            for key, value in changes.items():
                text = set_value(text, "format" if key in FormatSettings.model_fields else None, key, value)
            if text.encode("utf-8") == raw:
                return paper
            try:
                PaperToml.model_validate(tomllib.loads(text))
            except ValidationError as exc:
                raise _validation_error(exc, f"{paper.dir}/{TOML_FILE}") from exc
            reviewed = self._reviewed(paper, before)
            try:
                paper_files.write_text(folder, path, text, paper=paper.id)
                after, digest = self._load_toml(paper)
                events = [self._updated_event(paper, after, digest, actor)]
                if reviewed is not None and after.venue == before.venue:
                    now = self._prepare(paper, after)
                    if (now.sources, now.figure_data) == (reviewed.sources, reviewed.figure_data):
                        events.append(self._still_reviewed(paper, now.sources_sha256))
                self.ws.commit(events)
            except BaseException:
                paper_files.write_bytes(folder, path, raw, paper=paper.id)
                raise
        return self.get(paper.id)

    def _reviewed(self, paper: Paper, toml: PaperToml) -> Prepared | None:
        """The current sources when the last self-check stands for them."""
        last = paper.last_review
        if last is None:
            return None
        try:
            prepared = self._prepare(paper, toml)
        except OrangeError:  # without its template nobody can tell
            return None
        stands = prepared.sources_sha256 in (last.get("sources_sha256"), last.get("accepted_sources_sha256"))
        return prepared if stands else None

    @staticmethod
    def _still_reviewed(paper: Paper, sources_sha256: str) -> NewEvent:
        data = {"round": (paper.last_review or {}).get("round"), "items": [], "reason": "format_changed",
                "cause": "format_changed", "sources_sha256": sources_sha256}  # fmt: skip
        return NewEvent(type=pevents.PAPER_REVIEW_ACCEPTED, actor=Actor.system(), subject=paper.id, data=data)

    # --- create --------------------------------------------------------------------------------
    def create(
        self,
        *,
        title: str,
        type: str | PaperType = PaperType.EMPIRICAL,
        paper_language: str | None = None,
        venue: str | None = None,
        template: str | None = None,
        points: Sequence[str] = (),
        experiments: Sequence[str] = (),
        runs: Sequence[str] = (),
        authors: Iterable[Mapping[str, Any] | str] = (),
        keywords: Sequence[str] = (),
        prefix: str = PAPER_PREFIX,
        actor: Actor | None = None,
    ) -> Paper:
        """Create ``papers/<ID>-<venue-slug>/`` with paper.toml, outline.md and the sections of the type."""
        try:
            prefix = check_prefix(prefix)
        except ValueError as exc:
            raise PaperPrefixInvalid(str(exc), details={"prefix": prefix}) from exc
        language_raw = paper_language or self.ws.config.locale.paper_language
        try:
            language = normalize_paper_language(language_raw)
        except ValueError as exc:
            raise PaperLanguageUnsupported(str(exc), details={"language": str(language_raw)}) from exc
        author_list = [self._author({"name": a} if isinstance(a, str) else dict(a)) for a in authors]
        point_ids = self._check_points(points)
        exp_ids = self._check_experiments(experiments)
        run_ids = self._check_runs(runs)
        venue_id = self._check_venue(venue)
        if template:
            template_id = get_template(self.ws, template, language=language).check_ready().id
        else:
            venue_template = self.venues.get(venue_id).template if venue_id else None
            template_id = default_template_id(language, venue_template, self.ws, venue_id)
        ptype = PaperType(type)
        draft = dict(
            title=title,
            type=ptype,
            paper_language=language,
            venue=venue_id,
            template=template_id,
            points=point_ids,
            experiments=exp_ids,
            runs=run_ids,
            authors=author_list,
            keywords=list(keywords),
            sections=list(DEFAULT_SECTIONS[ptype]),
        )
        try:
            PaperToml.model_validate({"id": f"{prefix}0001", **draft})
        except ValidationError as exc:
            raise _validation_error(exc, TOML_FILE) from exc
        papers_root = self.ws.paths.papers
        papers_root.mkdir(parents=True, exist_ok=True)
        with self.ws.transaction():
            pid = self.ws.allocate_display_id(prefix)
            slug = _venue_slug(venue_id)
            name = f"{pid}-{slug}" if slug else pid
            target = papers_root / name
            if target.exists() or target.is_symlink():
                raise PaperFilesFailed(
                    f"{target} already exists", details={"path": f"papers/{name}", "reason": "exists"}
                )
            toml = PaperToml.model_validate({"id": pid, **draft})
            values = self._collect(toml)
            files = {
                TOML_FILE: paper_toml_text(toml),
                OUTLINE_FILE: outline_md(toml),
                VALUES_FILE: render_values_tex(pid, values),
                VALUES_JSON: render_values_json(pid, values),
                **{f"sections/{s}.tex": section_file(pid, s, language) for s in toml.sections},
            }
            tmp = Path(tempfile.mkdtemp(prefix=f".{name}.", suffix=".tmp", dir=papers_root))
            try:
                for rel, text in files.items():
                    path = tmp / rel
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(text, encoding="utf-8")
                os.chmod(tmp, 0o755)
                os.rename(tmp, target)
            except OSError as exc:
                shutil.rmtree(tmp, ignore_errors=True)
                raise PaperFilesFailed(
                    f"cannot write {target}: {exc.strerror or exc}",
                    details={
                        "path": f"papers/{name}",
                        "reason": "no_space" if exc.errno == errno.ENOSPC else "write_failed",
                    },
                ) from exc
            try:
                self.ws.commit(
                    NewEvent(
                        type=pevents.PAPER_CREATED,
                        actor=actor or Actor.user(),
                        subject=pid,
                        data={
                            "display_id": pid,
                            "dir": f"papers/{name}",
                            **pevents.metadata_data(toml),
                            "toml_sha256": _sha(files[TOML_FILE].encode("utf-8")),
                        },
                    )
                )
            except BaseException:
                shutil.rmtree(target, ignore_errors=True)
                raise
        self._ensure_ignored()
        return self.get(pid)

    def _ensure_ignored(self) -> None:
        from orange_core.workspace import ensure_gitignore_line

        for line in (BUILD_GITIGNORE_LINE, EXPORT_GITIGNORE_LINE):
            try:
                ensure_gitignore_line(self.ws.paths.gitignore, line)
            except OSError as exc:
                log.warning("cannot add %s to .gitignore: %s", line, exc)

    @staticmethod
    def _author(data: dict[str, Any]) -> PaperAuthor:
        try:
            return PaperAuthor.model_validate(data)
        except ValidationError as exc:
            raise _validation_error(exc, "authors") from exc

    def _check_points(self, points: Sequence[str]) -> list[str]:
        from orange_core.points.service import PointNotFound

        state = self.ws.state.points
        out: list[str] = []
        for raw in points:
            m = re.match(r"^[Pp]?0*(\d+)$", str(raw).strip())
            pid = f"P{int(m.group(1)):04d}" if m and int(m.group(1)) > 0 else str(raw)
            if state.get(pid) is None:
                raise PointNotFound(f"research point {raw} does not exist", details={"point_id": str(raw)})
            if pid not in out:
                out.append(pid)
        return out

    def _check_experiments(self, experiments: Sequence[str]) -> list[str]:
        svc = ExperimentService(self.ws)
        out: list[str] = []
        for raw in experiments:
            exp = svc.get_experiment(str(raw))
            if exp.id not in out:
                out.append(exp.id)
        return out

    def _check_runs(self, runs: Sequence[str]) -> list[str]:
        svc = ExperimentService(self.ws)
        out: list[str] = []
        for raw in runs:
            run = svc.get_run(str(raw))
            if run.mark is RunMark.VOID:
                raise RunNotCitable(
                    f"run {run.id} is void and cannot be used by a paper", details={"run": run.id}
                )
            if run.id not in out:
                out.append(run.id)
        return out

    def _check_venue(self, venue: str | None) -> str | None:
        if not venue:
            return None
        if not self.venues.has(venue):
            from orange_core.venues.errors import VenueNotFound

            raise VenueNotFound(f"no venue or tier profile {venue!r}", details={"venue": venue, "id": venue})
        return self.venues.get(venue).id

    # --- values ----------------------------------------------------------------------------------
    def _collect(self, toml: PaperToml) -> ValuesResult:
        svc = ExperimentService(self.ws)
        return collect_values(toml, svc.list_runs(), svc.ledger(citable_only=True))

    def values(self, paper_id: str, *, write: bool = True, actor: Actor | None = None) -> ValuesResult:
        """The paper's ledger values; regenerates ``orange-values.tex`` / ``values.json`` (only when
        they changed)."""
        toml = self.read_toml(paper_id, actor=actor)
        paper = self.get(paper_id)
        result = self._collect(toml)
        if write:
            self.ws.ensure_writable()
            folder = self.paper_dir(paper)
            paper_files.write_text(folder, folder / VALUES_FILE, render_values_tex(paper.id, result), paper=paper.id)
            paper_files.write_text(folder, folder / VALUES_JSON, render_values_json(paper.id, result), paper=paper.id)
        return result

    def values_view(self, paper_id: str) -> dict[str, Any]:
        """The paper's ledger values, read-only (the web's "Numbers from the ledger" panel): the same
        shape as :meth:`values` plus ``keys_used`` (the sorted ``\\ov`` / ``\\ovn`` keys the body uses)
        and ``unknown_keys`` (used but no value of this paper — the build stops at them). Writes
        nothing and appends no event: ``paper.toml`` is read without syncing, the body is scanned
        without recording. When the body cannot be read (a linked section, a broken template), the
        values are still returned with ``keys_used: null``, ``unknown_keys: null`` and
        ``keys_error: {code, message, details}``. An invalid ``paper.toml`` raises as for the POST."""
        toml = self.read_toml(paper_id, sync=False)
        paper = self.get(paper_id)
        result = self._collect(toml)
        out: dict[str, Any] = {
            "paper": paper.id,
            "file": f"{paper.dir}/{VALUES_FILE}",
            "values": [v.as_json() for v in result.values],
            "runs": result.runs,
            "excluded": result.excluded,
            "unused_formats": result.unused_formats,
            "keys_used": None,
            "unknown_keys": None,
        }
        try:
            folder = self.paper_dir(paper)
            present, _missing = body_files(folder, toml)
            for rel in present:  # a linked body file is refused like the section view refuses it
                paper_files.check_file(folder, folder / rel, paper=paper.id)
            report = lint_files(self._body(paper, toml), values=result.by_key())
        except OrangeError as exc:
            out["keys_error"] = {"code": exc.code, "message": exc.message, "details": exc.details}
            return out
        keys = sorted(report.keys_used)
        known = result.by_key()
        out["keys_used"] = keys
        out["unknown_keys"] = [k for k in keys if k not in known]
        return out

    # --- body files ----------------------------------------------------------------------------
    def _sanitize_body(self, paper: Paper, toml: PaperToml) -> SanitizeReport:
        """Sanitize every present body file (sections and what they ``\\input``)."""
        folder = self.paper_dir(paper)
        present, _missing = body_files(folder, toml)
        try:
            environments = self._template(toml).spec.environments
        except Exception:  # a broken template is reported by the build; the body is still checked
            environments = []
        return sanitize_paper(
            folder, present, figures_dir=self.ws.paths.results_figures, environments=environments
        )

    def _body_checked(self, paper: Paper, toml: PaperToml) -> list[tuple[str, str]]:
        """Like :meth:`_body`, but refuses the first unreadable body file with
        :class:`~orange_core.papers.errors.PaperSourceUnreadable`."""
        report = self._sanitize_body(paper, toml)
        for finding in report.findings:
            if finding.code in ("not_utf8", "file_too_large", "file_link"):
                rel = finding.detail if finding.code == "file_link" and finding.detail else finding.file
                raise PaperSourceUnreadable(
                    f"{rel} of paper {paper.id} cannot be read ({finding.code})",
                    details={"file": rel, "reason": finding.code, "paper": paper.id},
                )
            if finding.code == "path_outside_paper" and finding.token is None:
                rel = finding.detail or finding.file
                raise PaperSourceUnreadable(
                    f"{rel} of paper {paper.id} cannot be read (file_link)",
                    details={"file": rel, "reason": "file_link", "paper": paper.id},
                )
        return [(f"{paper.dir}/{rel}", report.texts[rel]) for rel in report.files]

    def _body(self, paper: Paper, toml: PaperToml) -> list[tuple[str, str]]:
        """``(workspace-relative file, text)`` of every body file (sections and what they input)."""
        report = self._sanitize_body(paper, toml)
        return [(f"{paper.dir}/{rel}", report.texts[rel]) for rel in report.files]

    def lint_numbers(self, paper_id: str, *, actor: Actor | None = None, record: bool = True) -> LintReport:
        """Numbers of the body that are not ``\\ov{}`` values (``docs/dev/WRITING.md`` §4)."""
        toml = self.read_toml(paper_id, actor=actor, sync=record)
        paper = self.get(paper_id)
        values = self._collect(toml)
        report = lint_files(self._body(paper, toml), values=values.by_key())
        if record:
            summary = {
                "ok": report.ok,
                "findings": len(report.findings),
                "raw_numbers": len(report.raw),
                "files": len(report.files),
            }
            self._record(paper, pevents.PAPER_LINTED, summary, paper.last_lint, actor)
        return report

    def cite_check(self, paper_id: str, *, actor: Actor | None = None, write_bib: bool = True) -> CiteReport:
        """The citation gate over the body; writes ``library.bib`` with the cited verified entries."""
        toml = self.read_toml(paper_id, actor=actor)
        paper = self.get(paper_id)
        entries = Library.for_workspace(self.ws).list()
        report = check_citations(self._body(paper, toml), entries)
        if self.ws.read_only:
            write_bib = False
            report.bib_written = False
        if write_bib:
            folder = self.paper_dir(paper)
            paper_files.write_text(
                folder, folder / BIB_FILE, render_bib(paper.id, report.bib_keys, entries), paper=paper.id
            )
        summary = {
            "ok": report.ok,
            "errors": report.errors,
            "warnings": report.warnings,
            "todos": report.todos,
            "cited": len(report.cited),
        }
        self._record(paper, pevents.PAPER_CITE_CHECKED, summary, paper.last_cite_check, actor)
        return report

    def _record(
        self,
        paper: Paper,
        event_type: str,
        summary: dict[str, Any],
        last: dict[str, Any] | None,
        actor: Actor | None,
    ) -> None:
        if last is not None and all(last.get(k) == v for k, v in summary.items()):
            return
        try:
            with self.ws.transaction():
                self.ws.commit(
                    NewEvent(type=event_type, actor=actor or Actor.user(), subject=paper.id, data=summary)
                )
        except Exception as exc:  # read-only workspaces still lint
            log.debug("paper %s: %s not recorded: %s", paper.id, event_type, exc)

    # --- build ---------------------------------------------------------------------------------
    def _profile(self, venue: str | None) -> VenueProfile | None:
        """The profile of ``venue`` as its file reads now; ``None`` when there is none."""
        if not venue:
            return None
        self.venues.refresh()
        return self.venues.get(venue) if self.venues.has(venue) else None

    def _template_id(self, paper: Paper | PaperToml) -> str:
        if paper.template:
            return paper.template
        profile = self._profile(paper.venue)
        return default_template_id(paper.paper_language, profile.template if profile else None, self.ws, paper.venue)

    def _template(self, toml: PaperToml) -> Template:
        return get_template(self.ws, self._template_id(toml), language=toml.paper_language)

    def _template_problem(self, toml: PaperToml) -> dict[str, Any] | None:
        """The gate ``template_*`` when no build can use the paper's template."""
        try:
            self._template(toml).check()
        except _TEMPLATE_ERRORS as exc:
            return _template_gate(exc)
        return None

    def set_template_venues(self, template_id: str, venues: Sequence[str]) -> Template:
        """Say of which venues a template of the user's own folder is the official one. A venue that is added must
        have a profile; one that lost it may stay."""
        before = get_template(self.ws, template_id).spec.venues
        return set_venues(self.ws, template_id, [v if v in before else self._check_venue(v) or v for v in venues])

    def templates(self, locale: str = "en") -> list[dict[str, Any]]:
        """Every template as the clients list it. ``hides_user_template``: the project brings one of the same id;
        ``papers``: those of this project that use it."""
        own = home_paths(create=False).root / "templates"
        papers = self.list()
        return [
            tpl.as_json(locale)
            | {
                "hides_user_template": tpl.layer == "project" and (own / tpl.id).is_dir(),
                "papers": [p.id for p in papers if p.template == tpl.id],
            }
            for tpl in list_templates(self.ws)
        ]

    def papers_with_template(self, template_id: str) -> list[str]:
        """The papers of this project whose ``paper.toml`` names the template, as last recorded."""
        return [p.id for p in self.list() if p.template == template_id]

    def add_template(
        self, source: Source, *, name: str | None = None, venue: str | None = None, sample: str | None = None, replace: bool = False
    ) -> Template:
        """Add a publisher's template to the user's own folder and try it
        (:func:`orange_core.papers.templatestore.add`); ``venue``: whose official template it is."""
        return templatestore.add(
            source, name=name, venue=self._check_venue(venue), sample=sample, replace=replace, used_by=self.papers_with_template
        )

    def own_template(self, template_id: str) -> Template:
        """A template of the user's own folder, also when the project brings one of the same id."""
        try:
            template = get_template(None, template_id)
        except TemplateNotFound:
            template = None
        if template is None or template.layer != "user":
            raise not_yours(self.ws, template_id)
        return template

    def try_template(self, template_id: str) -> Template:
        return templatestore.try_again(self.own_template(template_id))

    def remove_template(self, template_id: str) -> list[str]:
        """Delete a template of the user's own folder; the papers of this project that used it."""
        papers = self.papers_with_template(template_id)
        templatestore.remove(template_id, self.ws)
        return papers

    def venue_templates(self, venue: str | None, language: str) -> list[Template]:
        """The official templates of ``venue`` for papers in ``language``, the automatic choice first."""
        profile = self._profile(venue)
        return venue_templates(self.ws, venue, language, profile.template if profile else None) if venue else []

    def page_limit(self, toml: PaperToml) -> layout.PageLimit:
        """The page limit of the paper: its own (``[format]``), else the one in the venue's profile."""
        profile = self._profile(toml.venue)
        stated = profile.length if profile is not None else None
        counts = stated.counts if stated is not None else None
        own, template = toml.format, self._template_id(toml)
        return layout.PageLimit(
            pages=own.page_limit or (stated.pages if stated is not None else None),
            counts=(own.page_limit_counts or counts or "main_text") if own.page_limit else counts,
            own=own.page_limit is not None,
            venue=toml.venue,
            general=template in DEFAULT_TEMPLATES.values(),
            official=template in {t.id for t in self.venue_templates(toml.venue, toml.paper_language)},
        )

    def _uncounted(self, toml: PaperToml) -> tuple[str, ...]:
        """The last sections when the venue does not count them (only where the limit is for the main text)."""
        profile = self._profile(toml.venue)
        names = profile.length.uncounted_sections if profile is not None and profile.length is not None else None
        return uncounted_sections(toml, names) if names and self.page_limit(toml).counts in (None, "main_text") else ()

    def _names(self, toml: PaperToml) -> anonymity.Names:
        """Whether the PDF prints the authors: what ``[format] names`` says, else what the venue asks for."""
        profile = self._profile(toml.venue)
        return anonymity.Names(toml.format.names or "auto", profile is not None and profile.author_names == "hidden")

    def _ideation_models(self, toml: PaperToml) -> list[str]:
        models: list[str] = []
        state = self.ws.state.points
        for pid in toml.points:
            point = state.get(pid)
            if point is None:
                continue
            for model in getattr(point.provenance, "models", ()) or ():
                if model and model not in models:
                    models.append(model)
            for review in getattr(point, "reasoning_reviews", ()) or ():
                model = getattr(review, "model", None)
                if model and model not in models:
                    models.append(model)
            for check in (point.reasoning_check, *(rev.check for rev in point.revisions)):
                if check:
                    for defect in check.defects:
                        if defect.check and (model := defect.check.model) and model not in models:
                            models.append(model)
        return models

    def figure_inputs(self) -> FigureInputs:
        """The runs and ledger entries a figure may be drawn from (``figures.write_provenance``)."""
        svc = ExperimentService(self.ws)
        return FigureInputs.of(svc.list_runs(), svc.ledger())

    def venue_policy(self, toml: PaperToml) -> tuple[AiPolicy | None, bool]:
        """Policy and whether a named profile is missing, including after a file edit."""
        if not toml.venue:
            return None, False
        self.venues.refresh()
        if not self.venues.has(toml.venue):
            return None, True
        return self.venues.get(toml.venue).ai_policy, False

    def _policy_gates(self, toml: PaperToml) -> list[dict[str, Any]]:
        policy, missing = self.venue_policy(toml)
        if missing:
            return [{"gate": "venue_profile_missing", "items": [toml.venue]}]
        if policy is not None and policy.ai_text_allowed is False:
            rewritten = toml.disclosure.ai_text_rewritten_on
            if rewritten is not None:
                now_utc = utcnow()
                latest_today = max(now_utc.date(), now_utc.astimezone().date())
                if rewritten > latest_today:
                    return [{"gate": "ai_text_rewrite_future", "items": [rewritten.isoformat()]}]
            refs = {
                entry.ref for entry in self.ai_use(toml.id)
                if entry.target == "section" and entry.action in ("generated", "revised")
                and (rewritten is None or entry.date > rewritten)
            }
            affected = [n for n in (*toml.sections, *toml.appendix) if f"sections/{n}.tex" in refs]
            if affected:
                return [{"gate": "ai_text_prohibited", "items": affected}]
        return []

    def _prepare(
        self, paper: Paper, toml: PaperToml, *, engine: Any = None, template: Template | None = None, omit_names: bool = False
    ) -> Prepared:
        policy, _ = self.venue_policy(toml)
        folder = self.paper_dir(paper)
        return prepare(
            paper_id=paper.id,
            paper_dir=folder,
            rel_dir=paper.dir,
            toml=toml,
            template=template or self._template(toml),
            values=self._collect(toml),
            library=Library.for_workspace(self.ws).list(),
            ai_entries=aiuse.read_entries(folder / aiuse.AI_USE_FILE, folder=folder, paper=paper.id),
            ai_policy=policy,
            ideation_models=self._ideation_models(toml),
            figures_dir=self.ws.paths.results_figures,
            figure_inputs=self.figure_inputs(),
            engine=engine,
            source_date_epoch=_source_date_epoch(paper),
            uncounted=self._uncounted(toml),
            omit_names=omit_names or self._names(toml).omit,
        )

    def build(
        self,
        paper_id: str,
        *,
        engine: str = "auto",
        timeout_s: float = DEFAULT_TIMEOUT_S,
        actor: Actor | None = None,
        idem: str | None = None,
    ) -> BuildResult:
        """Build the PDF in ``build/`` (synchronous). Gate failures are a result (``ok: false`` with
        the stage), not an exception; no TeX engine raises :class:`TexEngineNotFound`.

        ``idem`` (the build step of a writing or review job): steps run at least once, so a step may
        build again after it recorded its build. The same sources give the same PDF bytes (the build
        is reproducible), and then the build is recorded once; a build that differs — other sources,
        another TeX — is recorded too (:meth:`_record_build`), so the last recorded build always
        describes ``build/`` and :meth:`pdf_path` serves its PDF. The build is recorded while the
        per-paper build lock is held: no other build can replace ``build/`` in between."""
        self.ws.ensure_writable()
        toml = self.read_toml(paper_id, actor=actor)
        paper = self.get(paper_id)
        transition = plan_transition(paper.status, PaperAction.BUILD)  # refuses cancelled / archived papers
        self._template(toml).check_ready()
        lock = self._lock(paper.id, timeout=0)
        try:
            lock.acquire()
        except filelock.Timeout as exc:
            raise BuildRunning(f"paper {paper.id} is being built", details={"paper": paper.id}) from exc
        try:
            prepared = self._prepare(paper, toml)
            if prepared.ok:
                tex = discover_engine(engine, program=prepared.template.spec.engine, bib_backend=None)
                # with the engine known (bibliography fallbacks); the sources are read and checked
                # again, so this second result is checked again too
                prepared = self._prepare(paper, toml, engine=tex)
            if not prepared.ok:
                materialize(prepared, write_build=False)
                result = refused(prepared)
            else:
                build_dir = materialize(prepared)
                result = compile_build(prepared, tex, build_dir, timeout_s=timeout_s)
            self._record_build(paper, result, transition.to_status if result.ok else None, actor, idem)
        finally:
            lock.release()
        return result

    def _record_build(
        self,
        paper: Paper,
        result: BuildResult,
        to: PaperStatus | None,
        actor: Actor | None,
        idem: str | None = None,
    ) -> None:
        engine = result.engine or {}
        data = {
            "ok": result.ok,
            "stage": result.stage,
            "engine": engine.get("kind") if result.engine else None,
            "program": result.program,
            "template": result.template,
            "bibliography": result.bibliography,
            "errors": len(result.errors),
            "warnings": len(result.warnings),
            "pages": result.pages,
            "pdf": result.pdf,
            "pdf_sha256": result.pdf_sha256,
            "sources_sha256": result.sources_sha256,
            "template_sha256": result.template_sha256,
            "duration_ms": result.duration_ms,
            "undefined_citations": result.undefined_citations,
            "undefined_references": result.undefined_references,
            "issues": _issue_summaries(result),
        }
        if result.format is not None:
            data["format"] = result.format.model_dump(mode="json", exclude_none=True)
        if isinstance(engine.get("version"), str) and engine.get("version"):
            data["engine_version"] = str(engine["version"])[:200]
        if isinstance(engine.get("image_digest"), str) and engine.get("image_digest"):
            data["image_digest"] = str(engine["image_digest"])[:200]
        with self.ws.transaction():
            fresh = self.get(paper.id)
            key = idem
            if idem and self._replayed(idem):
                # the step ran before and recorded its build (steps are at least once, ARCHITECTURE.md
                # §6); this execution built again, and build/ now holds what it built
                if _same_build(fresh.last_build, data):
                    return  # recorded already: the same PDF bytes (a reproducible build), the same outcome
                # another PDF or outcome (changed sources, another TeX): record it, so that the last
                # build — and pdf_path — describe build/. The key names the state this record
                # supersedes: an execution that finds the same state again writes nothing new.
                key = f"{idem}:rev{fresh.revision}"
                if self._replayed(key):
                    return
            built = NewEvent(
                type=pevents.PAPER_BUILT, actor=actor or Actor.user(), subject=paper.id, data=data, idem=key
            )
            batch = [built]
            # the gates passed on the build before this one
            passed = fresh.last_build.template_sha256 if fresh.last_build is not None else None
            if fresh.status == PaperStatus.SUBMITTABLE and (
                (result.sources_sha256 and result.sources_sha256 != fresh.submitted_sources_sha256)
                or (passed and result.template_sha256 and result.template_sha256 != passed)
            ):
                # the sources that passed the gates, or the files of the template, changed: no longer submittable
                step = plan_transition(fresh.status, PaperAction.REOPEN)
                batch.append(
                    self._status_event(
                        fresh, step.action, step.to_status, None, "sources_changed", Actor.system()
                    )
                )
            if to is not None and to.value != fresh.status:
                try:
                    step = plan_transition(fresh.status, PaperAction.BUILD)
                except InvalidPaperTransition:
                    step = None
                if step is not None and step.changes_status:
                    batch.append(self._status_event(fresh, step.action, step.to_status, None, None, actor))
            self.ws.commit(batch)

    def export_word(
        self,
        paper_id: str,
        *,
        csl: str | None = None,
        reference_doc: str | None = None,
        timeout_s: float = 120,
        actor: Actor | None = None,
        idem: str | None = None,
    ) -> WordResult:
        """Export LaTeX one way to ``export/<ID>.docx`` and record its report (synchronous)."""
        self.ws.ensure_writable()
        toml = self.read_toml(paper_id, actor=actor)
        paper = self.get(paper_id)
        plan_transition(paper.status, PaperAction.BUILD)  # the same cancelled / archived refusal as a build
        style = resolve_csl(csl, toml.paper_language)
        reference = read_reference_doc(reference_doc)
        pandoc = find_pandoc()
        lock = self._lock(paper.id, timeout=0, purpose="word")
        try:
            lock.acquire()
        except filelock.Timeout as exc:
            raise WordRunning(f"paper {paper.id} is being exported to Word", details={"paper": paper.id}) from exc
        try:
            prepared = self._prepare(paper, toml)
            if prepared.ok:
                result, data = run_word_export(
                    prepared, csl=style, reference_doc=reference, timeout_s=timeout_s, pandoc=pandoc
                )
            else:
                result = WordResult(
                    ok=False,
                    stage=prepared.stage,
                    paper=paper.id,
                    pandoc_version=pandoc.version_text,
                    csl=style.id,
                    reference_doc="custom" if reference is not None else "default",
                    sources_sha256=prepared.sources_sha256,
                    cited=list(prepared.cite.bib_keys),
                    errors=[issue for issue in prepared.issues if issue.severity == "error"],
                    warnings=[issue for issue in prepared.issues if issue.severity == "warning"],
                )
                data = None
            folder = self.paper_dir(paper)
            export_dir = folder / "export"
            paper_files.check_folder(folder, export_dir, paper=paper.id)
            export_dir.mkdir(parents=True, exist_ok=True)
            paper_files.check_folder(folder, export_dir, paper=paper.id)
            if result.ok and data is not None:
                paper_files.write_bytes(folder, export_dir / f"{paper.id}.docx", data, paper=paper.id)
            report = json.dumps(result.as_json(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"
            paper_files.write_text(folder, export_dir / "word-report.json", report, paper=paper.id)
            self._record_word(paper, result, actor, idem)
            self._ensure_ignored()
        finally:
            lock.release()
        return result

    def _record_word(self, paper: Paper, result: WordResult, actor: Actor | None, idem: str | None) -> None:
        data = result.model_dump(mode="json", exclude={"errors", "warnings"})
        data.update(
            errors=len(result.errors), warnings=len(result.warnings), issues=_issue_summaries(result)
        )
        with self.ws.transaction():
            fresh = self.get(paper.id)
            key = idem
            if idem and self._replayed(idem):
                if _same_word(fresh.last_word, data):
                    return
                key = f"{idem}:rev{fresh.revision}"
                if self._replayed(key):
                    return
            self.ws.commit(
                NewEvent(
                    type=pevents.PAPER_WORD_EXPORTED,
                    actor=actor or Actor.user(),
                    subject=paper.id,
                    data=data,
                    idem=key,
                )
            )

    def word_report(self, paper_id: str) -> dict[str, Any] | None:
        """The last Word report, or ``None`` when this paper has none."""
        paper = self.get(paper_id)
        folder = self.paper_dir(paper)
        try:
            data = json.loads(paper_files.read_text(folder, folder / "export" / "word-report.json", paper=paper.id))
        except (OSError, UnicodeDecodeError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def word_bytes(self, paper_id: str) -> bytes:
        """DOCX bytes whose SHA-256 is exactly the last successful Word record's hash."""
        paper = self.get(paper_id)
        path = self.paper_dir(paper) / "export" / f"{paper.id}.docx"
        last = paper.last_word
        data: bytes | None = None
        if last is not None and last.ok and last.sha256:
            try:
                fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
                with os.fdopen(fd, "rb") as fh:
                    if stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                        data = fh.read()
            except OSError:
                data = None
        if data is None or last is None or _sha(data) != last.sha256:
            raise PaperNotFound(
                f"paper {paper.id} has no Word export", details={"paper": paper.id, "reason": "no_word"}
            )
        return data

    def pdf_bytes(self, paper_id: str) -> bytes:
        """The bytes of ``build/main.pdf`` of the last successful build (404 otherwise): read once, never
        through a link, and served only when their SHA-256 is the one that build recorded — a running
        build rewrites ``build/``, and a build without a recorded hash proves nothing about the file."""
        paper = self.get(paper_id)
        path = self.paper_dir(paper) / BUILD_DIR / "main.pdf"
        last = paper.last_build
        data: bytes | None = None
        if last is not None and last.ok and last.pdf_sha256:
            try:
                fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0))
                with os.fdopen(fd, "rb") as fh:
                    if stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                        data = fh.read()
            except OSError:
                data = None
        if data is None or last is None or _sha(data) != last.pdf_sha256:
            raise PaperNotFound(
                f"paper {paper.id} has no built PDF", details={"paper": paper.id, "reason": "no_pdf"}
            )
        return data

    def anonymous_pdf(self, paper_id: str, *, engine: str = "auto", timeout_s: float = DEFAULT_TIMEOUT_S) -> bytes:
        """The PDF of the last build as it is without the author names: what the self-check shows the models. The
        names never get into it, so nobody has to find them in the author block of some class. Built in a
        temporary folder, unless the last build leaves the names out itself."""
        pdf, paper = self.pdf_bytes(paper_id), self.get(paper_id)
        last = paper.last_build
        if last is None or (last.format is not None and last.format.names == "omit"):
            return pdf
        toml = self.read_toml(paper_id, sync=False)
        tex = discover_engine(engine, program=self._template(toml).spec.engine, bib_backend=None)
        prepared = self._prepare(paper, toml, engine=tex, omit_names=True)
        detail = "its sources are not those of the last build"
        if prepared.ok and prepared.sources_sha256 == last.sources_sha256 and last.template_sha256 in (None, prepared.template.sha256):
            self.ws.paths.cache_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="paper-copy-", dir=self.ws.paths.cache_dir) as folder:
                copy = replace(prepared, paper_dir=Path(folder))
                result = compile_build(copy, tex, materialize(copy), timeout_s=timeout_s)
                if result.ok:
                    return (Path(folder) / BUILD_DIR / "main.pdf").read_bytes()
                detail = next((issue.message or issue.code for issue in result.errors), "TeX failed")
        raise AnonymousCopyFailed(
            f"the copy of {paper.id} without the author names was not built: {detail}",
            details={"paper": paper.id, "detail": detail},
        )

    def pdf_path(self, paper_id: str) -> Path:
        """``build/main.pdf`` of the last successful build (404 otherwise; see :meth:`pdf_bytes`, which a
        caller that reads the file uses: the file may change after this check)."""
        self.pdf_bytes(paper_id)
        return self.paper_dir(self.get(paper_id)) / BUILD_DIR / "main.pdf"

    # --- gates and status -----------------------------------------------------------------------
    def gates(self, paper_id: str) -> list[dict[str, Any]]:
        """Failing gates of the submittable state (empty: the paper may be marked submittable).
        Reads only: nothing is written or recorded."""
        return self._gates(paper_id)[0]

    def cited_keys(self, paper_id: str) -> list[str]:
        """Every citekey the paper's body cites, in order of first appearance (nothing recorded)."""
        toml = self.read_toml(paper_id, sync=False)
        paper = self.get(paper_id)
        return list(check_citations(self._body(paper, toml), []).cited)

    def _stale_retractions(self, citekeys: Sequence[str]) -> list[str]:
        """Cited citable entries whose retraction status was not checked successfully within
        :data:`~orange_core.references.retractions.GATE_MAX_AGE` (gate ``retractions_unchecked``)."""
        from orange_core.references.retractions import retraction_fresh

        if not citekeys:
            return []
        entries = {e.citekey: e for e in Library.for_workspace(self.ws).list()}
        now = utcnow()
        return [
            key
            for key in dict.fromkeys(citekeys)
            if (entry := entries.get(key)) is not None and entry.citable and not retraction_fresh(entry, now=now)
        ]

    def _gates(self, paper_id: str) -> tuple[list[dict[str, Any]], str]:
        """``(failing gates, sources_sha256 of the sources they were checked on)``."""
        toml = self.read_toml(paper_id, sync=False)
        paper = self.get(paper_id)
        failing = self._policy_gates(toml)
        if not toml.authors:
            failing.append({"gate": "authors"})
        lint = self.lint_numbers(paper.id, record=False)
        if not lint.ok:
            failing.append({"gate": "lint_numbers", "count": len(lint.findings)})
        prepared: Prepared | None = None
        try:
            prepared = self._prepare(paper, toml, template=self._template(toml).check())
        except _TEMPLATE_ERRORS as exc:  # nothing below can be checked without it but the review and the build
            failing.append(_template_gate(exc))
        if prepared is not None:
            if prepared.cite.errors:
                failing.append({"gate": "citations", "count": prepared.cite.errors})
            if prepared.cite.todos:
                failing.append({"gate": "todos", "count": prepared.cite.todos})
            stale = self._stale_retractions(prepared.cite.bib_keys)
            if stale:
                failing.append({"gate": "retractions_unchecked", "count": len(stale), "items": stale})
            unsafe = [
                i
                for i in prepared.issues
                if i.severity == "error" and i.stage in ("sanitize", "figures", "prepare")
            ]
            if unsafe:
                failing.append({"gate": "sources", "count": len(unsafe)})
            if any(i.code == "disclosure_not_placed" for i in prepared.issues):
                failing.append({"gate": "disclosure_not_placed"})
            if prepared.disclosure.needs_statement:
                failing.append({"gate": "disclosure_missing"})
        fresh = self.get(paper.id)
        failing += self._names_printed(fresh, toml)
        review = fresh.last_review
        if review is None:
            if fresh.review_waived is None:
                failing.append({"gate": "review_missing"})
        else:
            accepted = set(review.get("accepted") or [])
            still = [i for i in review.get("open_blockers") or [] if i not in accepted]
            if still:
                failing.append(
                    {"gate": "review_blockers", "count": len(still), "round": review.get("round"), "items": still}
                )
            # the latest round must have reviewed the current text (or the user accepted it for it)
            if prepared is not None and prepared.sources_sha256 not in (review.get("sources_sha256"), review.get("accepted_sources_sha256")):
                failing.append({"gate": "review_outdated", "round": review.get("round")})
        last = fresh.last_build
        if last is None or not last.ok:
            failing.append({"gate": "build"})
        else:
            outdated = prepared is not None and (
                last.sources_sha256 != prepared.sources_sha256
                or last.template_sha256 not in (None, prepared.template.sha256)
            )
            if outdated:
                failing.append({"gate": "build_outdated"})
            if prepared is not None:
                failing += self._format_gates(fresh, toml, last, outdated=outdated)
            if last.undefined_citations:
                failing.append({"gate": "undefined_citations", "count": last.undefined_citations})
            if last.undefined_references:
                failing.append({"gate": "undefined_references", "count": last.undefined_references})
        return failing, prepared.sources_sha256 if prepared is not None else ""

    def _verdict(self, toml: PaperToml, build: BuildRecord, limit: layout.PageLimit) -> str:
        facts = build.format
        current = facts is not None and (facts.pages.uncounted, build.template, facts.names == "omit") == (
            self._uncounted(toml), self._template_id(toml), self._names(toml).omit
        )  # fmt: skip
        return layout.verdict(facts, limit, current=current and not self._template_changed(toml, build))

    def _template_changed(self, toml: PaperToml, build: BuildRecord) -> bool:
        """Whether the template can build and has other files than the last build. With one that cannot, that build is
        all there is to show."""
        try:
            return build.template_sha256 not in (None, self._template(toml).check().sha256)
        except _TEMPLATE_ERRORS:
            return False

    def _format_gates(self, paper: Paper, toml: PaperToml, last: BuildRecord, *, outdated: bool) -> list[dict[str, Any]]:
        """Whether the pages of the last build keep to the limit: a gate only where the two can be compared; and
        whether a PDF without author names still shows them. ``outdated``: the user is told to build again already."""
        limit, omit = self.page_limit(toml), self._names(toml).omit
        verdict = self._verdict(toml, last, limit)
        if verdict == "outdated" or last.format is None:
            return [{"gate": "format_unchecked"}] if (omit or limit.obstacle is None) and not outdated else []
        gates: list[dict[str, Any]] = []
        if verdict == "over":
            venue = [self._venue_name(toml.venue)] if toml.venue else []
            gates.append(
                {"gate": "pages_over_limit", "count": limit.counted(last.format.pages), "limit": limit.pages,
                 "counts": limit.counts or "main_text", "own": limit.own, "items": venue}
            )  # fmt: skip
        if omit and "names" in last.format.unchecked and not outdated:
            gates.append({"gate": "format_unchecked", "detail": "names"})
        return gates + (self._not_anonymous(paper, last.format) if omit else [])

    # --- author names (docs/dev/WRITING.md §6c) ---
    def _names_printed(self, paper: Paper, toml: PaperToml) -> list[dict[str, Any]]:
        """The gate when the names are set to be printed for a venue that reviews blind, unless the user accepted that
        for this venue."""
        names = self._names(toml)
        accepted = (paper.format_accepted or {}).get("names_printed") or {}
        if not names.blind or names.omit or (accepted.get("venue"), accepted.get("names")) == (toml.venue, names.setting):
            return []
        return [{"gate": "names_printed", "items": [self._venue_name(toml.venue or "")]}]

    @staticmethod
    def _accepted_places(paper: Paper) -> tuple[set[str], int]:
        """The hashes that the user accepted, and how many places more, which were only counted."""
        accepted = (paper.format_accepted or {}).get("not_anonymous") or {}
        return set(accepted.get("places") or []), accepted.get("more") or 0

    @staticmethod
    def _blocking(facts: LayoutFacts) -> tuple[list[str], int]:
        """The hashes of the places that show who the authors are, and how many more there are than a build records."""
        hashes = [place.hash for place in facts.places if place.code in anonymity.BLOCKING]
        return hashes, facts.more_places if len(hashes) == len(facts.places) else 0

    def _not_anonymous(self, paper: Paper, facts: LayoutFacts) -> list[dict[str, Any]]:
        """The gate for the places that show who the authors are and that the user has not accepted."""
        (hashes, more), (accepted, accepted_more) = self._blocking(facts), self._accepted_places(paper)
        still = len(set(hashes) - accepted) + max(0, more - accepted_more)
        return [{"gate": "not_anonymous", "count": still}] if still else []

    def accept_format(
        self, paper_id: str, gate: str, *, reason: str, expected_revision: int | None = None, actor: Actor | None = None
    ) -> Paper:
        """The user accepts an open gate about the author names, with a reason (``paper.format_accepted``):
        ``names_printed`` for the venue and the setting of now, ``not_anonymous`` for every place the last build
        found (those that it only counted, by their number). ``expected_revision``: of the paper whose places the user saw."""
        from orange_core.errors import ConflictError, ValidationFailed

        text = " ".join((reason or "").split())[:2000]
        if not text:
            raise ValidationFailed("give the reason for accepting", details={"field": "reason"})
        plan_transition(self.get(paper_id).status, PaperAction.BUILD)  # the same cancelled / archived refusal as a build
        toml = self.read_toml(paper_id, sync=False)
        with self.ws.transaction():
            paper = self.get(paper_id)
            if expected_revision is not None and expected_revision != paper.revision:
                raise ConflictError(
                    "the paper changed since it was read",
                    details={"paper": paper.id, "revision": paper.revision, "expected_revision": expected_revision},
                )
            names, build = self._names(toml), paper.last_build
            facts = build.format if build is not None and build.ok else None
            data: dict[str, Any] | None = None
            if gate == "names_printed" and self._names_printed(paper, toml):
                data = {"venue": toml.venue, "names": names.setting}
            elif (
                gate == "not_anonymous" and build is not None and facts is not None and names.omit
                and self._verdict(toml, build, self.page_limit(toml)) != "outdated" and self._not_anonymous(paper, facts)
            ):  # fmt: skip
                hashes, more = self._blocking(facts)
                data = {"places": hashes} | ({"more": more} if more else {})
            if data is None:
                raise FormatNothingToAccept(f"{gate} is not open", details={"gate": gate, "reason": "not_open"})
            self.ws.commit(
                NewEvent(
                    type=pevents.PAPER_FORMAT_ACCEPTED, actor=actor or Actor.user(), subject=paper.id,
                    data={"gate": gate, "reason": text, **data},
                )
            )  # fmt: skip
        return self.get(paper_id)

    def _names_view(self, paper: Paper, toml: PaperToml) -> dict[str, Any]:
        """What the clients say about the author names. ``case``: ``printed``, ``omitted_venue`` (it reviews blind),
        ``omitted_own`` (the user's setting), ``printed_blind`` (printed although it reviews blind), ``hidden`` (to be
        printed, but not in the last PDF: the template leaves them out; ``switches``: the lines of its ``main`` that
        decide), ``not_written`` (Orange cannot fill in the author block of the template)."""
        names, build = self._names(toml), paper.last_build
        facts = build.format if build is not None and build.ok else None
        changed = build is not None and build.ok and self._template_changed(toml, build)
        view: dict[str, Any] = {
            "setting": names.setting,
            "venue": self._venue_name(toml.venue) if toml.venue else None,
            "blind": names.blind,
            "accepted": names.blind and not names.omit and not self._names_printed(paper, toml),
            # the last PDF is from before the setting, the venue's rule or the template changed
            "outdated": changed or (build is not None and build.ok and ((facts.names if facts else None) == "omit") != names.omit),
            "acknowledgements_left_out": names.omit and any(anonymity.thanks(Path(rel).stem) for rel in body_files(self.paper_dir(paper), toml)[0]),
        }
        if names.omit:
            return view | {"case": "omitted_own" if names.setting == "omit" else "omitted_venue"}
        if facts is not None and not changed and facts.names == "print" and facts.names_in_pdf is False:
            template = next((t for t in list_templates(self.ws) if t.id == self._template_id(toml)), None)
            if template is not None and template.layer != "builtin" and build is not None and build.template == template.id:
                front, notes = template.spec.front, (template.report or {}).get("notes") or []
                switches = [str(i) for n in notes if isinstance(n, dict) and n.get("code") == "switches" for i in n.get("items") or []]
                return view | {
                    "case": "not_written" if front is not None and front.authors == "none" else "hidden",
                    "switches": switches, "main": str(template.root / template.spec.main),
                }  # fmt: skip
        return view | {"case": "printed_blind" if names.blind else "printed"}

    def _places_view(self, paper: Paper, toml: PaperToml, facts: LayoutFacts) -> list[dict[str, Any]]:
        """The places with what the clients show: the name instead of its number, the ``words`` around it, and whether
        the user accepted it (a word that is accepted for the whole paper also where it may be a name)."""
        (accepted, _), authors, folder = self._accepted_places(paper), toml.authors, self.paper_dir(paper)
        words: dict[str, str] = {}
        for file in {place.file for place in facts.places if place.author and place.file and place.file.endswith(".tex")}:
            with contextlib.suppress(PaperFileLink, OSError, ValueError):
                rel = file.removeprefix(f"{paper.dir}/")
                words |= anonymity.words_at(authors, file, paper_files.read_text(folder, folder / rel, paper=paper.id))
        alone = {place.author for place in facts.places if place.code == "name_alone" and place.hash in accepted}
        return [
            place.model_dump(mode="json", exclude_none=True)
            | {"blocking": place.code in anonymity.BLOCKING}
            | {"accepted": place.hash in accepted or (place.code == "name_maybe" and place.author in alone)}
            | ({"name": authors[place.author - 1].name} if place.author and place.author <= len(authors) else {})
            | ({"words": words[place.hash]} if place.hash in words else {})
            for place in facts.places
        ]

    def _venue_name(self, venue: str) -> str:
        profile = self._profile(venue)
        return profile.name.get(self.ws.config.locale.ui_locale) if profile is not None else venue

    def _status_event(
        self,
        paper: Paper,
        action: PaperAction,
        to: PaperStatus,
        before: PaperStatus | None,
        reason: str | None,
        actor: Actor | None,
        extra: Mapping[str, Any] | None = None,
    ) -> NewEvent:
        data: dict[str, Any] = {"from": paper.status, "to": to.value, "action": action.value}
        if before is not None:
            data["status_before"] = before.value
        if reason:
            data["reason"] = reason[:2000]
        data.update(extra or {})
        return NewEvent(
            type=pevents.PAPER_STATUS_CHANGED, actor=actor or Actor.user(), subject=paper.id, data=data
        )

    def mark(
        self,
        paper_id: str,
        action: str | PaperAction,
        *,
        reason: str | None = None,
        expected_revision: int | None = None,
        actor: Actor | None = None,
    ) -> Paper:
        """A user action on the paper's status (``confirm_outline``, ``mark_submittable``,
        ``reopen``, ``cancel``, ``resume``, ``archive``, ``restore``)."""
        from orange_core.errors import ConflictError

        raw = str(getattr(action, "value", action)).strip()
        act = parse_action(raw)
        paper = self.get(paper_id)
        if act is None or act not in USER_ACTIONS:
            raise InvalidPaperTransition(
                f"{raw!r} is not an action you can take on a paper",
                details={"status": paper.status, "action": raw, "reason": "not_a_user_action",
                         "allowed": ", ".join(sorted(a.value for a in USER_ACTIONS))},
            )  # fmt: skip
        actor = actor or Actor.user()
        extra: list[NewEvent] = []
        gates_passed = False
        sources_sha256: str | None = None
        if act is PaperAction.MARK_SUBMITTABLE:
            failing, sources_sha256 = self._gates(paper.id)
            if failing:
                raise InvalidPaperTransition(
                    f"paper {paper.id} is not submittable yet",
                    details={"status": paper.status, "action": act.value, "reason": "gates_failed",
                             "gates": ", ".join(g["gate"] for g in failing), "failing": failing},
                )  # fmt: skip
            gates_passed = True
        if act is PaperAction.CONFIRM_OUTLINE:
            text = self.check_outline_confirmable(paper.id)
            extra.append(
                NewEvent(
                    type=pevents.PAPER_OUTLINE_CONFIRMED,
                    actor=actor,
                    subject=paper.id,
                    data={"sha256": _sha(text)},
                )
            )
        with self.ws.transaction():
            paper = self.get(paper.id)
            if expected_revision is not None and expected_revision != paper.revision:
                raise ConflictError(
                    "the paper changed since it was read",
                    details={
                        "paper": paper.id,
                        "revision": paper.revision,
                        "expected_revision": expected_revision,
                    },
                )
            step = plan_transition(
                paper.status,
                act,
                status_before=paper.status_before,
                actor_kind=actor.kind,
                gates_passed=gates_passed,
            )
            before = step.status_before
            data: dict[str, Any] = {}
            if act is PaperAction.MARK_SUBMITTABLE and sources_sha256:
                data["sources_sha256"] = sources_sha256
            if act is PaperAction.ARCHIVE and paper.status == PaperStatus.CANCELLED and paper.status_before:
                data["status_before_cancel"] = paper.status_before  # what resume returns to after restore
            if (
                act is PaperAction.RESTORE
                and step.to_status is PaperStatus.CANCELLED
                and paper.status_before_cancel
            ):
                before = PaperStatus(paper.status_before_cancel)
            events = list(extra)
            if act is PaperAction.MARK_SUBMITTABLE:
                # record any unsynced paper.toml edit (e.g. a rewrite declaration) before the status change
                toml, digest = self._load_toml(paper)
                if digest != paper.toml_sha256:
                    events.insert(0, self._updated_event(paper, toml, digest, actor))
            self.ws.commit(
                [*events, self._status_event(paper, act, step.to_status, before, reason, actor, data)]
            )
        return self.get(paper.id)

    def check_outline_confirmable(self, paper_id: str) -> bytes:
        """The bytes of ``outline.md`` when they can be confirmed; else
        :class:`~orange_core.papers.states.InvalidPaperTransition` (``details.reason = no_outline``): an
        empty or missing file, or the untouched scaffold of ``create`` (headings and placeholders only),
        is no outline — confirming it would let the writing job skip the outliner and draft every
        section from empty plans. A linked ``outline.md`` raises
        :class:`~orange_core.papers.errors.PaperFileLink`. ``confirm_outline`` and the answer routes
        (before they answer the writing job's outline question) use this one check."""
        paper = self.get(paper_id)
        folder = self.paper_dir(paper)
        try:
            text = paper_files.read_bytes(folder, folder / OUTLINE_FILE, paper=paper.id)
        except OSError:
            text = b""
        if not text.strip() or self._is_scaffold_outline(paper, text.decode("utf-8", errors="replace")):
            raise InvalidPaperTransition(
                "write outline.md first, or let the writing job propose one",
                details={"status": paper.status, "action": PaperAction.CONFIRM_OUTLINE.value, "reason": "no_outline"},
            )
        return text

    def _is_scaffold_outline(self, paper: Paper, text: str) -> bool:
        """Whether ``text`` is still the scaffold ``create`` wrote (as ``paper.toml`` reads now). An
        invalid paper.toml cannot tell: then nothing counts as the scaffold."""
        try:
            toml = self.read_toml(paper.id, sync=False)
        except OrangeError:
            return False
        return text.replace("\r\n", "\n").strip() == outline_md(toml).strip()

    @staticmethod
    def _effective_status(paper: Paper) -> str:
        """The status a cancelled or archived paper had before (what ``resume`` / ``restore`` return
        to), else the status itself."""
        status = paper.status
        if status == PaperStatus.ARCHIVED and paper.status_before:
            status = paper.status_before
            if status == PaperStatus.CANCELLED:
                status = paper.status_before_cancel or status
        elif status == PaperStatus.CANCELLED and paper.status_before:
            status = paper.status_before
        return status

    # --- writing hooks (the writing job of B2 uses these) -----------------------------------------
    def _replayed(self, idem: str | None) -> bool:
        return bool(idem) and self.ws.events.get_by_idem(idem) is not None

    def propose_outline(
        self,
        paper_id: str,
        text: str,
        *,
        actor: Actor,
        idem: str | None = None,
        expected_sha256: str | None = None,
    ) -> Paper:
        """Write ``outline.md`` and move the paper to ``outline_pending`` (the user confirms it).

        ``expected_sha256`` (writing job): the SHA-256 of the ``outline.md`` the job read before its
        outliner call. When the file changed meanwhile (the user saved an edit from the web, or in an
        editor) the proposal is not written and :class:`~orange_core.errors.ConflictError` is raised
        (``details.sha256``: the current text's), so the user's edit is never overwritten silently. A
        file that already holds exactly this proposal (a re-executed step) is not a change."""
        from orange_core.errors import ConflictError

        paper = self.get(paper_id)
        with self.ws.transaction():
            if self._replayed(idem):
                return self.get(paper.id)
            paper = self.get(paper.id)
            step = plan_transition(paper.status, PaperAction.PROPOSE_OUTLINE)
            data = text if text.endswith("\n") else text + "\n"
            folder = self.paper_dir(paper)
            path = folder / OUTLINE_FILE
            if expected_sha256 is not None:
                try:  # read as the job and outline_view read it (text, universal newlines; no link)
                    current = paper_files.read_text(folder, path, paper=paper.id)
                except (OSError, UnicodeDecodeError):
                    current = ""
                current_sha = _sha(current.encode("utf-8"))
                if current_sha not in (expected_sha256, _sha(data.encode("utf-8"))):
                    raise ConflictError(
                        f"outline.md of {paper.id} changed while the outline was being written",
                        details={"paper": paper.id, "expected_sha256": expected_sha256, "sha256": current_sha},
                    )
            paper_files.write_text(folder, path, data, paper=paper.id)
            batch = [
                NewEvent(
                    type=pevents.PAPER_OUTLINE_PROPOSED,
                    actor=actor,
                    subject=paper.id,
                    data={"sha256": _sha(data.encode("utf-8"))},
                    idem=idem,
                )
            ]
            if step.changes_status:
                batch.append(self._status_event(paper, step.action, step.to_status, None, None, actor))
            self.ws.commit(batch)
        return self.get(paper.id)

    def write_section(
        self,
        paper_id: str,
        section: str,
        text: str,
        *,
        actor: Actor,
        ai_use: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None = None,
        idem: str | None = None,
        job_id: str | None = None,
        needed_references: Sequence[Mapping[str, Any]] | None = None,
        expected_sha256: str | None = None,
    ) -> Paper:
        """Write ``sections/<section>.tex`` (a section of paper.toml), record the AI use when given
        (``ai_use``: the fields of one entry, or a list of them, one per model whose text the section
        holds; with ``idem`` the first entry's id is derived from it and the n-th from ``<idem>:<n>``).

        ``idem`` (writing job): a second execution of the same step writes the same file and no second
        event; ``job_id`` is recorded with the event (a resumed job skips what it already wrote), and so
        are the works the section asked for (``needed_references``: keyword descriptions), so that a
        resumed job still searches them.

        ``expected_sha256`` (writing job): the SHA-256 of the file's text as the job read it before its
        model call (of ``""`` when there was no file). When the file changed meanwhile (the author saved
        an edit in an editor or the web) nothing is written, no AI use is recorded and
        :class:`~orange_core.errors.ConflictError` is raised (``details.sha256``: the current text's), so
        an edit is never overwritten silently. A file that already holds exactly this text (a
        re-executed step) is not a change."""
        from orange_core.errors import ConflictError

        toml = self.read_toml(paper_id, actor=actor)
        if section not in (*toml.sections, *toml.appendix):
            raise SectionInvalid(
                f"{section!r} is not a section of the paper", details={"section": section, "reason": "unknown"}
            )
        paper = self.get(paper_id)
        rel = f"sections/{section}.tex"
        data = text if text.endswith("\n") else text + "\n"
        with self.ws.transaction():
            paper = self.get(paper.id)
            step = plan_transition(paper.status, PaperAction.WRITE_SECTION)
            folder = self.paper_dir(paper)
            path = folder / rel
            if expected_sha256 is not None:
                try:  # read as the writing job reads it (text, universal newlines; no link)
                    current = paper_files.read_text(folder, path, paper=paper.id)
                except (OSError, UnicodeDecodeError):
                    current = ""
                current_sha = _sha(current.encode("utf-8"))
                if current_sha not in (expected_sha256, _sha(data.encode("utf-8"))):
                    raise ConflictError(
                        f"{rel} of {paper.id} changed while it was being written",
                        details={"paper": paper.id, "file": rel, "expected_sha256": expected_sha256,
                                 "sha256": current_sha},
                    )  # fmt: skip
            paper_files.write_text(folder, path, data, paper=paper.id)
            if not self._replayed(idem):
                event_data: dict[str, Any] = {"section": section, "sha256": _sha(data.encode("utf-8"))}
                if job_id:
                    event_data["job_id"] = job_id
                needs = [
                    {"description": str(n.get("description") or "")[:200], "reason": str(n.get("reason") or "")[:300]}
                    for n in (needed_references or [])[:10]
                    if str(n.get("description") or "").strip()
                ]
                if needs:
                    event_data["needed_references"] = needs
                batch = [
                    NewEvent(type=pevents.PAPER_SECTION_WRITTEN, actor=actor, subject=paper.id, data=event_data,
                             idem=idem)
                ]  # fmt: skip
                if step.changes_status:
                    batch.append(self._status_event(paper, step.action, step.to_status, None, None, actor))
                self.ws.commit(batch)
        entries = [e for e in ([ai_use] if isinstance(ai_use, Mapping) else list(ai_use or [])) if e]
        for n, entry in enumerate(entries):
            key = idem if n == 0 else f"{idem}:{n}"
            entry_id = f"aiu_{hashlib.sha256(key.encode()).hexdigest()[:24]}" if idem else None
            self.record_ai_use(paper.id, target="section", ref=rel, actor=actor, entry_id=entry_id, **dict(entry))
        return self.get(paper.id)

    def start_review(
        self,
        paper_id: str,
        *,
        actor: Actor,
        idem: str | None = None,
        job_id: str | None = None,
        rounds_done: int | None = None,
        max_rounds: int | None = None,
    ) -> Paper:
        """Open review round ``n + 1`` (``built`` / ``revising`` → ``reviewing``; plan §5.12). The round
        cap is ``max_rounds`` (default ``paper.toml`` ``[review] max_rounds``) over ``rounds_done``: the
        rounds the review job held so far (without a job: every round of the paper)."""
        toml = self.read_toml(paper_id, actor=actor)
        with self.ws.transaction():
            if self._replayed(idem):
                return self.get(paper_id)
            paper = self.get(paper_id)
            step = plan_transition(
                paper.status,
                PaperAction.START_REVIEW,
                review_round=paper.review_round if rounds_done is None else rounds_done,
                max_review_rounds=max_rounds or toml.review.max_rounds,
            )
            data: dict[str, Any] = {"round": paper.review_round + 1}
            if job_id:
                data["job_id"] = job_id
            self.ws.commit(
                [
                    NewEvent(type=pevents.PAPER_REVIEW_STARTED, actor=actor, subject=paper.id, data=data, idem=idem),
                    self._status_event(paper, step.action, step.to_status, None, None, actor),
                ]
            )
        return self.get(paper_id)

    def finish_review(
        self,
        paper_id: str,
        *,
        actor: Actor,
        idem: str | None = None,
        job_id: str | None = None,
        summary: Mapping[str, Any] | None = None,
        aborted: bool = False,
    ) -> Paper:
        """Close the current review round (``reviewing`` → ``revising``). ``summary`` (the review job)
        is recorded with ``paper.reviewed``: counts, the open blockers, fingerprints and the folder;
        ``aborted``: the round ended without a review (the job stopped), nothing is recorded as reviewed."""
        with self.ws.transaction():
            if self._replayed(idem):
                return self.get(paper_id)
            paper = self.get(paper_id)
            step = plan_transition(paper.status, PaperAction.FINISH_REVIEW)
            data: dict[str, Any] = {"round": paper.review_round}
            if job_id:
                data["job_id"] = job_id
            if aborted:
                data["aborted"] = True
            else:
                data.update(dict(summary or {}))
                data["round"] = paper.review_round
            self.ws.commit(
                [
                    NewEvent(type=pevents.PAPER_REVIEWED, actor=actor, subject=paper.id, data=data, idem=idem),
                    self._status_event(paper, step.action, step.to_status, None, "aborted" if aborted else None, actor),
                ]
            )
        return self.get(paper_id)

    def check_reviewable(self, paper_id: str) -> PaperToml:
        """Refuse a review job that could not run (before it exists): only a paper that is being drafted,
        built or revised can be reviewed — a paper without sections, a submittable one (``reopen`` it
        first), a cancelled or archived one are refused (``papers.invalid_transition``), and so is one
        whose ``reviews/``, ``reports/`` or ``ai-use.jsonl`` is a link (``papers.file_link``) or whose
        template cannot be used (``papers.template_*``: the reviewers read the built PDF). A paper left
        ``reviewing`` by a job that stopped is accepted: the new job closes that round first."""
        paper = self.get(paper_id)
        toml = self.read_toml(paper.id, sync=False)
        allowed = (PaperStatus.DRAFTING, PaperStatus.BUILT, PaperStatus.REVISING, PaperStatus.REVIEWING)
        if paper.status not in allowed:
            raise InvalidPaperTransition(
                f"paper {paper.id} cannot be reviewed while it is {paper.status}",
                details={
                    "paper": paper.id,
                    "status": paper.status,
                    "action": "start_review",
                    "reason": "submittable" if paper.status == PaperStatus.SUBMITTABLE else "not_allowed",
                },
            )
        from orange_core.papers.review import REVIEWS_DIR

        self._check_job_files(paper, REVIEWS_DIR)  # its rounds, its report, the AI use of its revisions
        self._template(toml).check()
        return toml

    def check_cite_support(self, paper_id: str) -> PaperToml:
        """Refuse a citation support check that could not run (before a job exists): unknown paper
        (404), cancelled or archived paper (``papers.invalid_transition``), a linked
        ``cite-support/``, ``report.json``, ``report.md``, ``<cache_dir>/cite-support``,
        ``reports/`` or ``ai-use.jsonl`` (``papers.file_link``), or an unreadable body file
        (``papers.source_unreadable``)."""
        paper = self.get(paper_id)
        toml = self.read_toml(paper.id, sync=False)
        if paper.status in (PaperStatus.CANCELLED, PaperStatus.ARCHIVED):
            raise InvalidPaperTransition(
                f"paper {paper.id} cannot run citation support check while it is {paper.status}",
                details={"status": paper.status, "action": "cite_support", "reason": "not_allowed"},
            )
        from orange_core.papers.cite_support import CITE_SUPPORT_DIR, REPORT_JSON, REPORT_MD

        self._check_job_files(paper, CITE_SUPPORT_DIR)
        folder = self.paper_dir(paper)
        cs_dir = folder / CITE_SUPPORT_DIR
        paper_files.check_file(folder, cs_dir / REPORT_JSON, paper=paper.id)
        paper_files.check_file(folder, cs_dir / REPORT_MD, paper=paper.id)
        cache_cs = self.ws.paths.cache_dir / CITE_SUPPORT_DIR
        paper_files.check_folder(self.ws.paths.cache_dir, cache_cs, paper=paper.id)
        self._body_checked(paper, toml)
        return toml

    def _check_job_files(self, paper: Paper, *folders: str) -> None:
        """Refuse a job whose generated files would go through a link (``papers.file_link``): the folders
        it writes into (``reports/``, and ``reviews/`` for a review job) must be no link, wherever one
        would point, and ``ai-use.jsonl`` no link. The job's own writes refuse a link planted later."""
        folder = self.paper_dir(paper)
        for name in (REPORTS_DIR, *folders):
            paper_files.check_folder(folder, folder / name, paper=paper.id)
        paper_files.check_file(folder, folder / aiuse.AI_USE_FILE, paper=paper.id)

    def accept_review(
        self,
        paper_id: str,
        *,
        reason: str,
        items: Sequence[str] | None = None,
        actor: Actor | None = None,
    ) -> Paper:
        """The user accepts the open blockers of the latest review round (all of them, or ``items``),
        recorded as ``paper.review_accepted`` with the reason: they no longer block the submittable
        state. Without ``items``, a round that reviewed an earlier text is also accepted for the current
        sources (``sources_sha256``: the ``review_outdated`` gate). Without any review round the
        acceptance waives the self-check (round 0)."""
        from orange_core.papers.errors import ReviewItemNotFound, ReviewNothingToAccept

        text = " ".join((reason or "").split())[:2000]
        if not text:
            from orange_core.errors import ValidationFailed

            raise ValidationFailed("give the reason for accepting", details={"field": "reason"})
        actor = actor or Actor.user()
        current: str | None = None
        try:
            paper = self.get(paper_id)
            current = self._prepare(paper, self.read_toml(paper.id, sync=False)).sources_sha256
        except OrangeError:
            current = None  # sources that cannot be prepared: no acceptance of the current text
        with self.ws.transaction():
            paper = self.get(paper_id)
            last = paper.last_review
            if last is None:
                data: dict[str, Any] = {"round": 0, "items": [], "reason": text}
            else:
                accepted = set(last.get("accepted") or [])
                open_items = [i for i in last.get("open_blockers") or [] if i not in accepted]
                wanted = [i.strip().upper() for i in items or [] if i and i.strip()]
                for item in wanted:
                    if item not in open_items:
                        raise ReviewItemNotFound(
                            f"{item} is not an open blocker of review round {last.get('round')}",
                            details={"item": item, "round": last.get("round"), "open": ", ".join(open_items)},
                        )
                chosen = wanted or open_items
                outdated = (
                    not wanted
                    and current is not None
                    and current not in (last.get("sources_sha256"), last.get("accepted_sources_sha256"))
                )
                if not chosen and not outdated:
                    raise ReviewNothingToAccept(
                        f"review round {last.get('round')} has no open blocker",
                        details={"round": last.get("round")},
                    )
                data = {"round": last.get("round"), "items": chosen, "reason": text}
                if outdated:
                    data["sources_sha256"] = current
            self.ws.commit(NewEvent(type=pevents.PAPER_REVIEW_ACCEPTED, actor=actor, subject=paper.id, data=data))
        return self.get(paper_id)

    def review_rounds(self, paper_id: str) -> list[dict[str, Any]]:
        """Summaries of the paper's review rounds (``reviews/round-<N>/review.json``), newest first."""
        import json

        from orange_core.papers import review as rv

        paper = self.get(paper_id)
        folder = self.paper_dir(paper)
        out: list[dict[str, Any]] = []
        for n in reversed(rv.list_rounds(folder)):
            rnd = rv.read_round(folder, n)
            if rnd is None:
                continue
            counts = rv.severity_counts(rnd.items)
            raw_resp = rv.read_round_text(folder, rnd.round, rv.RESPONSE_FILE)
            has_response = raw_resp is not None
            revised = False
            if raw_resp:
                try:
                    parsed_resp = json.loads(raw_resp)
                except ValueError:
                    parsed_resp = None
                if isinstance(parsed_resp, dict):
                    revised = any(
                        isinstance(sec, dict) and sec.get("status") == "revised"
                        for sec in (parsed_resp.get("sections") or [])
                    )
            out.append(
                {
                    "round": rnd.round,
                    "kind": rnd.kind,
                    "job_id": rnd.job_id,
                    "created_at": rnd.created_at,
                    "blockers": counts["blocker"],
                    "majors": counts["major"],
                    "minors": counts["minor"],
                    "open_blockers": rv.open_blockers(rnd.items),
                    "dropped": len(rnd.dropped),
                    # pieces of the hidden_text blocker (text a trimmed figure cuts off is apart)
                    "hidden_pieces": blocking_pieces(rnd.hidden_text.get("pieces")),
                    "dir": f"{paper.dir}/{rv.REVIEWS_DIR}/round-{rnd.round}",
                    "response": has_response,
                    "revised": revised,
                    "panel": rnd.panel,
                    "disputed": [i.id for i in rnd.items if i.ac == "disputed"],
                    "set_aside": len(rnd.set_aside),
                }
            )
        return out

    def review_round(self, paper_id: str, round_no: int | None = None) -> dict[str, Any]:
        """One review round (default the latest): ``review.json``, the Markdown, the response (if the
        round was followed by a revision) and the acceptance state."""
        import json

        from orange_core.papers import review as rv
        from orange_core.papers.errors import ReviewNotFound

        paper = self.get(paper_id)
        folder = self.paper_dir(paper)
        rounds = rv.list_rounds(folder)
        number = round_no if round_no is not None else (rounds[-1] if rounds else 0)
        rnd = rv.read_round(folder, number) if number in rounds else None
        if rnd is None:
            raise ReviewNotFound(
                f"paper {paper.id} has no review round {number}", details={"paper": paper.id, "round": number}
            )

        def text(name: str) -> str | None:
            return rv.read_round_text(folder, number, name)  # a linked file or folder of the round: None

        response: Any = None
        raw = text(rv.RESPONSE_FILE)
        if raw:
            try:
                response = json.loads(raw)
            except ValueError:
                response = None
        last = paper.last_review or {}
        accepted = list(last.get("accepted") or []) if last.get("round") == number else []
        return {
            **rnd.model_dump(mode="json"),
            "dir": f"{paper.dir}/{rv.REVIEWS_DIR}/round-{number}",
            "markdown": text(rv.ROUND_MD) or "",
            "response": response,
            "response_markdown": text(rv.RESPONSE_MD),
            "accepted": accepted,
            "latest": number == (rounds[-1] if rounds else 0),
        }

    def record_ai_use(
        self,
        paper_id: str,
        *,
        target: str,
        ref: str,
        model: str,
        action: str = "generated",
        prompt_id: str | None = None,
        prompt_version: str | None = None,
        script: str | None = None,
        note: str | None = None,
        actor: Actor | None = None,
        entry_id: str | None = None,
    ) -> aiuse.AiUseEntry:
        """Append an AI-use ledger entry. A ``figure`` entry must name the plotting ``script``:
        figures are drawn by code, never by a generative model. ``entry_id`` (writing job: derived
        from the step's idempotency key) appends the entry only once."""
        paper = self.get(paper_id)
        if target == "figure" and not (script or "").strip():
            raise GeneratedFigureForbidden(
                "research figures may never be produced by generative models; record the plotting code instead",
                details={"figure": ref},
            )
        try:
            entry = aiuse.AiUseEntry(
                id=entry_id or new_id("aiu"),
                target=target,  # type: ignore[arg-type]
                ref=ref,
                model=model,
                prompt_id=prompt_id,
                prompt_version=prompt_version,
                date=utcnow().date(),
                action=action,  # type: ignore[arg-type]
                script=script,
                note=note,
            )
        except ValidationError as exc:
            loc = ".".join(str(p) for p in exc.errors()[0]["loc"]) if exc.errors() else "entry"
            raise AiUseInvalid(f"incomplete AI-use entry ({loc})", details={"reason": loc}) from exc
        with self._lock(paper.id, timeout=60, purpose="ai-use"), self.ws.transaction():
            folder = self.paper_dir(paper)
            path = folder / aiuse.AI_USE_FILE
            # a linked ai-use.jsonl is refused (papers.file_link): never read, never appended to
            if entry_id is not None:
                entries = aiuse.read_entries(path, folder=folder, paper=paper.id)
                existing = next((e for e in entries if e.id == entry_id), None)
                if existing is not None:
                    return existing
            aiuse.append_entry(path, entry, folder=folder, paper=paper.id)
            self.ws.commit(
                NewEvent(
                    type=pevents.PAPER_AI_USE_RECORDED,
                    actor=actor or Actor.system(),
                    subject=paper.id,
                    data={
                        "entry_id": entry.id,
                        "target": entry.target,
                        "ref": entry.ref,
                        "action": entry.action,
                        "model": entry.model,
                    },
                )
            )
        return entry

    def ai_use(self, paper_id: str) -> list[aiuse.AiUseEntry]:
        """The AI-use ledger; a linked ``ai-use.jsonl`` is refused (``papers.file_link``), never read."""
        paper = self.get(paper_id)
        folder = self.paper_dir(paper)
        return aiuse.read_entries(folder / aiuse.AI_USE_FILE, folder=folder, paper=paper.id)

    # --- read-only views for clients (web paper page) ---------------------------------------------
    def ai_use_view(self, paper_id: str) -> dict[str, Any]:
        """The AI-use ledger and the statement the next build would typeset (read-only: nothing is
        written or recorded). ``disclosure`` is ``None`` when ``paper.toml`` is invalid or its template cannot
        be used (``disclosure_error``)."""
        paper = self.get(paper_id)
        entries = self.ai_use(paper.id)
        out: dict[str, Any] = {
            "paper": paper.id,
            "file": f"{paper.dir}/{aiuse.AI_USE_FILE}",
            "items": [e.model_dump(mode="json", exclude_none=True) for e in entries],
            "disclosure": None,
            "submission_file": None,
        }
        try:
            toml = self.read_toml(paper.id, sync=False)
            prepared = self._prepare(paper, toml)
        except (PaperConfigInvalid, AiAuthorForbidden, *_TEMPLATE_ERRORS) as exc:
            out["disclosure_error"] = exc.to_dict()
            return out
        out["disclosure"] = prepared.disclosure.as_json()
        if prepared.disclosure.include and prepared.disclosure.outside:
            out["submission_file"] = f"{paper.dir}/{aiuse.SUBMISSION_TEXT}"
        return out

    def _section_names(self, paper: Paper, toml: PaperToml) -> list[tuple[str, str]]:
        """``(name, kind)`` of the paper's sections in reading order (``kind``: section | appendix);
        every ``sections/*.tex`` when paper.toml lists none (as the build does)."""
        if toml.sections or toml.appendix:
            return [*((n, "section") for n in toml.sections), *((n, "appendix") for n in toml.appendix)]
        present, _missing = body_files(self.paper_dir(paper), toml)
        return [(Path(rel).stem, "section") for rel in present]

    def sections(self, paper_id: str) -> list[dict[str, Any]]:
        """The section files of the paper (read-only): name, kind, file, whether it exists, size,
        SHA-256, whether Orange wrote it (``paper.section_written``) and whether it is a link (``link``:
        never followed, so ``exists`` is false and nothing of it is read)."""
        paper = self.get(paper_id)
        toml = self.read_toml(paper.id, sync=False)
        folder = self.paper_dir(paper)
        out: list[dict[str, Any]] = []
        for name, kind in self._section_names(paper, toml):
            path = folder / "sections" / f"{name}.tex"
            item: dict[str, Any] = {
                "name": name,
                "kind": kind,
                "file": f"{paper.dir}/sections/{name}.tex",
                "exists": False,
                "link": False,
                "written_by_orange": name in paper.sections_written,
                "bytes": None,
                "sha256": None,
            }
            try:
                data = paper_files.read_bytes(folder, path, paper=paper.id)
            except PaperFileLink:
                item["link"] = True
            except OSError:
                pass
            else:
                item.update(exists=True, bytes=len(data), sha256=_sha(data))
            out.append(item)
        return out

    #: At most this much of a section file is returned by :meth:`section_source`.
    SECTION_VIEW_MAX = 512 * 1024

    def section_source(self, paper_id: str, name: str) -> dict[str, Any]:
        """The LaTeX source of one section (read-only, at most :attr:`SECTION_VIEW_MAX` bytes). A name
        that is not a section of the paper, or a file that is a link or lies outside the paper folder,
        is refused (``papers.section_invalid``); a listed section without a file has ``exists: false``."""
        from orange_core.papers.model import SECTION_NAME_RE

        paper = self.get(paper_id)
        toml = self.read_toml(paper.id, sync=False)
        kinds = dict(self._section_names(paper, toml))
        if not SECTION_NAME_RE.match(name) or name not in kinds:
            raise SectionInvalid(
                f"{name[:40]!r} is not a section of paper {paper.id}",
                details={"section": name[:40], "paper": paper.id, "reason": "unknown"},
            )
        folder = self.paper_dir(paper)
        path = folder / "sections" / f"{name}.tex"
        out: dict[str, Any] = {
            "paper": paper.id,
            "name": name,
            "kind": kinds[name],
            "file": f"{paper.dir}/sections/{name}.tex",
            "exists": False,
            "text": "",
            "bytes": 0,
            "truncated": False,
            "sha256": None,
            "written_by_orange": name in paper.sections_written,
        }
        try:  # a link (or a file outside the paper folder) is refused: papers.file_link
            data = paper_files.read_bytes(folder, path, paper=paper.id)
        except OSError:
            return out
        shown = data[: self.SECTION_VIEW_MAX]
        out.update(
            exists=True,
            text=shown.decode("utf-8", errors="replace"),
            bytes=len(data),
            truncated=len(data) > len(shown),
            sha256=_sha(data),
        )
        return out

    #: At most this much of the end of ``build/main.log`` is returned by :meth:`build_log`.
    BUILD_LOG_MAX = 256 * 1024

    def build_log(self, paper_id: str) -> dict[str, Any]:
        """The TeX log of the last build (its last :attr:`BUILD_LOG_MAX` bytes), read-only. ``log`` is
        ``None`` when the last build stopped before TeX ran (its log would be an older build's), when
        there is no build, or when the file is missing or a link (a build stopped by the recorder
        check deletes its files). While a build of the paper runs (it holds the per-paper build lock),
        ``build/main.log`` is that build's partial log, not yet checked by the recorder: ``log`` is
        ``None`` and ``running`` is true."""
        paper = self.get(paper_id)
        folder = self.paper_dir(paper)
        path = folder / BUILD_DIR / "main.log"
        last = paper.last_build
        out: dict[str, Any] = {
            "paper": paper.id,
            "file": f"{paper.dir}/{BUILD_DIR}/main.log",
            "stage": last.stage if last is not None else None,
            "ok": last.ok if last is not None else None,
            "log": None,
            "bytes": 0,
            "truncated": False,
            "running": False,
        }
        lock = self._lock(paper.id, timeout=0)
        try:
            lock.acquire()
        except filelock.Timeout:
            out["running"] = True
            return out
        try:  # held while reading: no build can start and replace the file meanwhile
            if last is None or last.stage not in ("compile", "done"):
                return out
            if path.is_symlink() or not path.is_file() or not _inside(path, folder):
                return out
            try:
                with open(path, "rb") as fh:
                    size = fh.seek(0, os.SEEK_END)
                    fh.seek(max(0, size - self.BUILD_LOG_MAX))
                    data = fh.read(self.BUILD_LOG_MAX)
            except OSError:
                return out
        finally:
            lock.release()
        out.update(log=data.decode("utf-8", errors="replace"), bytes=size, truncated=size > len(data))
        return out

    def detail(self, paper_id: str) -> dict[str, Any]:
        """Paper + paper.toml + files for ``show`` (paper.toml problems are reported, not raised)."""
        paper = self.get(paper_id)
        toml: PaperToml | None = None
        toml_error: dict[str, Any] | None = None
        digest: str | None = None
        try:
            toml, digest = self._load_toml(paper)
        except (PaperConfigInvalid, AiAuthorForbidden) as exc:
            toml_error = exc.to_dict()
        shown = pevents.overlay_metadata(paper, toml) if toml is not None else paper
        out: dict[str, Any] = {**shown.as_json()}
        if toml is not None:
            out["toml"] = toml.model_dump(mode="json", exclude_none=True)
            out["toml_file_sha256"] = digest  # of the file as it is now (set_format changes only this one)
            limit = self.page_limit(toml)
            out["page_limit"] = {"pages": limit.pages, "counts": limit.counts, "own": limit.own}
        elif toml_error is not None:
            out["toml_error"] = toml_error
        folder = self.paper_dir(paper)
        out["files"] = {
            name: (folder / name).is_file()
            for name in (
                TOML_FILE,
                OUTLINE_FILE,
                VALUES_FILE,
                BIB_FILE,
                aiuse.DISCLOSURE_FILE,
                "main.tex",
                aiuse.AI_USE_FILE,
                f"{BUILD_DIR}/main.pdf",
                f"export/{paper.id}.docx",
            )
        }
        out["format"] = self._format_view(paper, toml)
        if toml is not None:
            out["author_names"] = self._names_view(paper, toml)
        try:
            out["ai_use_entries"] = len(self.ai_use(paper.id))
        except PaperFileLink as exc:  # a linked ai-use.jsonl is not read; the paper is still shown
            out["ai_use_entries"] = 0
            out["ai_use_error"] = exc.to_dict()
        if paper.status == PaperStatus.SUBMITTABLE and "toml" in out:
            # the gates are checked when the paper is marked; show the ones it fails now
            try:
                out["failing_gates"] = self.gates(paper.id)
            except (PaperConfigInvalid, AiAuthorForbidden, PaperFileLink) as exc:
                out["failing_gates"] = [{"gate": "sources", "error": exc.to_dict()}]
        elif paper.status not in (PaperStatus.CANCELLED, PaperStatus.ARCHIVED) and "toml" in out:
            try:
                if policy_gates := self._policy_gates(toml):
                    out["failing_gates"] = policy_gates
            except PaperFileLink:
                pass
        from orange_core.papers.states import allowed_actions

        out["actions"] = [a.value for a in allowed_actions(paper.status, actions=sorted(USER_ACTIONS))]
        return out

    def format_view(self, paper_id: str) -> dict[str, Any] | None:
        """What the last build looks like, for the user: the recorded facts, what its pages mean for the
        page limit (never stored: a corrected profile counts at once) and the words by which the user knows
        each thing; above all, that the template cannot be used. ``None`` before the first build."""
        paper = self.get(paper_id)
        try:
            return self._format_view(paper, self.read_toml(paper.id, sync=False))
        except (PaperConfigInvalid, AiAuthorForbidden):
            return self._format_view(paper, None)

    def _format_view(self, paper: Paper, toml: PaperToml | None) -> dict[str, Any] | None:
        build = paper.last_build
        if toml is None:  # paper.toml cannot be read: as it was recorded last
            toml = PaperToml(
                id=paper.id, title=paper.title or paper.id, paper_language=paper.paper_language, venue=paper.venue,
                template=paper.template, sections=list(paper.sections or ()),
            )  # fmt: skip
            with contextlib.suppress(ValidationError):  # a key that only a newer Orange knows
                toml.format = FormatSettings.model_validate(paper.format or {})
        problem = self._template_problem(toml)
        if build is None and problem is None:
            return None
        locale = self.ws.config.locale.ui_locale
        facts, limit, profile = build.format if build else None, self.page_limit(toml), self._profile(toml.venue)
        verdict = self._verdict(toml, build, limit) if build else "outdated"
        template_id = self._template_id(toml)
        template = next((t for t in list_templates(self.ws) if t.id == template_id), None)
        source = profile.template if profile is not None else None  # a template id, or where its files are
        view: dict[str, Any] = {
            "verdict": verdict,
            "state": {"within": "passed", "over": "failed"}.get(verdict, "not_compared"),
            "venue": {
                "id": toml.venue,
                "name": self._venue_name(toml.venue),
                "url": source if source and source.startswith("http") else None,
            }
            if toml.venue
            else None,
            "limit": limit.pages,
            "own_limit": limit.own,
            "profile_limit": profile.length.pages if profile is not None and profile.length is not None else None,
            "counts": limit.counts,
            "template": template_id,
            "template_name": template.spec.display_name(locale) if template is not None else template_id,
            "template_layer": template.layer if template is not None else None,
            "open_places": template.open_places if template is not None else [],
            "short_title": toml.format.short_title,
            "author_names": self._names_view(paper, toml),
        }
        if facts is not None and verdict != "outdated":  # those of another template or other rules mislead
            view |= facts.model_dump(mode="json", exclude={"names", "names_in_pdf", "places"})
            view["places"] = self._places_view(paper, toml, facts)
            if limit.counts is None and verdict in ("within", "over"):  # so by every rule
                view["counts"] = "all" if verdict == "within" else "main_text"
            view["counted"] = replace(limit, counts=view["counts"]).counted(facts.pages)
            view["uncounted"] = [section_title(name, locale) for name in facts.pages.uncounted]
            # over only by a figure or table that stands later than the text
            view["text_within"] = not problem and verdict == "over" and view["counts"] == "main_text" and (facts.pages.text_end or 0) <= (limit.pages or 0)
            if facts.pages.used is not None:  # to 5 %: more would promise too much
                view["pages"]["used_percent"] = max(5, 5 * round(facts.pages.used * 20))
            words = self._format_words(paper, facts)
            view["issues"] = [
                issue.model_dump(mode="json", exclude_none=True, exclude={"chart", "chart_sha256"}) | ({"what": what} if what else {})
                | ({"chart": chart} if (chart := self._chart_view(paper, issue)) else {})
                for issue, what in zip(facts.issues, words, strict=True)
            ]
        if problem:  # the pages are those of the last build, and no other build is possible
            why = {key: problem[key] for key in ("problem", "detail") if key in problem}
            view |= {"verdict": problem["gate"], "state": "failed"} | why
        return view

    def _chart_view(self, paper: Paper, issue: LayoutIssue) -> dict[str, Any]:
        """``chart`` of an issue about a chart that Orange drew: its ``name`` and the ``state``: ``redraw`` (Orange can
        draw it again, ``width_mm`` wide when it is printed too small), ``changed`` (that was done: the paper is to be
        built), or that the paper must first give it a width, at least ``width_mm``: ``scaled`` (it is printed smaller when it
        is drawn narrower) or ``narrow`` (it has no room for its runs and names there). ``papers``: the others that
        show it. Empty for a copy outside of ``results/figures/``, which is the user's."""
        if issue.chart is None:
            return {}
        name = issue.chart.removeprefix("figures/")
        chart = self.ws.paths.results_figures / name
        spec = chart.with_suffix(".chart.json")
        if "/" in name or (self.paper_dir(paper) / issue.chart).exists() or not spec.is_file():
            return {}
        view: dict[str, Any] = {"name": name, "state": "redraw"}
        with contextlib.suppress(OSError):
            if _sha(chart.read_bytes()) != issue.chart_sha256:
                return view | {"state": "changed"}
        if issue.width_mm is not None:
            least = _least_width_mm(spec)
            shown = math.ceil(least * layout.MIN_TEXT_PT / CHART_TEXT_PT)
            if not issue.scaled and issue.width_mm >= shown:
                view["width_mm"] = max(issue.width_mm, least)
            elif issue.code == "small_text":
                return view | {"state": "scaled" if issue.scaled else "narrow", "width_mm": max(issue.width_mm, shown)}
        if others := self._papers_with(name, but=paper):
            view["papers"] = others
        return view

    def _papers_with(self, figure: str, *, but: Paper) -> list[str]:
        """The other papers whose sections show ``results/figures/<figure>``."""
        include, found = re.compile(r"\{\s*figures/" + re.escape(figure) + r"\s*\}"), []
        for paper in sorted(self._state().values(), key=lambda p: p.id):
            if paper.id == but.id or paper.status in (PaperStatus.CANCELLED, PaperStatus.ARCHIVED):
                continue
            with contextlib.suppress(OrangeError, OSError, ValueError):  # no fault of the paper that is shown
                folder = self.paper_dir(paper)
                texts = (paper_files.read_text(folder, path, paper=paper.id) for path in folder.glob("sections/*.tex"))
                if not (folder / "figures" / figure).exists() and any(include.search(code_view(text)) for text in texts):
                    found.append(paper.id)
        return found

    def _format_words(self, paper: Paper, facts: LayoutFacts) -> list[str | None]:
        """The caption or the first words of each issue, from the file that was built (``build/`` has the
        lines the build reported, unless it holds a later build that was rolled back), else from the
        paper's own."""
        if not any(i.file for i in facts.issues):
            return [None] * len(facts.issues)
        folder = self.paper_dir(paper)
        try:
            self.pdf_bytes(paper.id)
            places = (folder / BUILD_DIR, folder)
        except PaperNotFound:
            places = (folder,)

        def read(rel: str) -> str:
            for path in (place / rel for place in places):
                try:
                    return paper_files.read_text(folder, path, paper=paper.id)
                except (PaperFileLink, OSError, ValueError):
                    continue
            return ""

        files = {i.file: read(i.file.removeprefix(f"{paper.dir}/")) for i in facts.issues if i.file}
        numbers = layout.label_numbers(read("main.aux"))
        return [layout.words_of(i, files[i.file], numbers) if i.file else None for i in facts.issues]

    # --- outline and proposed references (the writing job, docs/dev/WRITING.md part 2) ------------
    def writing_policy_block(self, paper_id: str, *, toml: PaperToml | None = None) -> str | None:
        """``None`` when Orange may write paper text for ``paper_id``, else
        ``"venue_profile_missing"`` or ``"ai_text_prohibited"``. Re-reads ``paper.toml`` unless
        passed and refreshes the venue registry so edits or removed profile files are noticed right
        away."""
        paper = self.get(paper_id)
        if toml is None:
            toml = self.read_toml(paper.id, sync=False)
        policy, missing = self.venue_policy(toml)
        if missing:
            return "venue_profile_missing"
        if policy is not None and policy.ai_text_allowed is False:
            return "ai_text_prohibited"
        return None

    def check_writing_policy(self, paper_id: str, *, toml: PaperToml | None = None) -> PaperToml:
        """Refuse writing text for ``paper_id`` when its venue profile cannot be read
        (``papers.venue_profile_missing``) or prohibits AI-generated text
        (``papers.ai_text_prohibited``). Re-reads ``paper.toml`` unless passed and refreshes the
        venue registry so edits or removed profile files are noticed right away."""
        from orange_core.papers.errors import AiTextProhibited, VenueProfileMissing

        paper = self.get(paper_id)
        if toml is None:
            toml = self.read_toml(paper.id, sync=False)
        reason = self.writing_policy_block(paper.id, toml=toml)
        if reason == "venue_profile_missing":
            raise VenueProfileMissing(
                f"cannot read the profile of {toml.venue}", details={"venue": toml.venue, "paper": paper.id}
            )
        if reason == "ai_text_prohibited":
            raise AiTextProhibited(
                f"the AI-use policy of {toml.venue} prohibits AI-generated text",
                details={"venue": toml.venue, "paper": paper.id},
            )
        return toml

    def check_writable(self, paper_id: str, sections: Sequence[str] | None = None) -> PaperToml:
        """Refuse a writing job that could not run: a cancelled, archived or reviewed paper
        (``papers.invalid_transition``), a missing venue profile (``papers.venue_profile_missing``),
        a venue whose AI-use policy prohibits AI-generated text (``papers.ai_text_prohibited``), an
        unknown section (``papers.section_invalid``), a linked ``outline.md``, section file,
        ``reports/`` or ``ai-use.jsonl`` (``papers.file_link``), a template that is not there or cannot be
        used (``papers.template_*``: the job would pay for text and then fail to build it)."""
        paper = self.get(paper_id)
        toml = self.read_toml(paper.id, sync=False)
        if paper.status in (PaperStatus.CANCELLED, PaperStatus.ARCHIVED, PaperStatus.REVIEWING):
            raise InvalidPaperTransition(
                f"paper {paper.id} cannot be written while it is {paper.status}",
                details={"status": paper.status, "action": "write_section", "reason": "not_allowed"},
            )
        self.check_writing_policy(paper.id, toml=toml)
        names = [*toml.sections, *toml.appendix]
        for name in sections or ():
            if name not in names:
                raise SectionInvalid(
                    f"{name!r} is not a section of paper {paper.id}", details={"section": name, "reason": "unknown"}
                )
        # files the job reads for its models: a link is refused before anything is asked (the job's
        # own reads refuse it again, papers.file_link)
        folder = self.paper_dir(paper)
        for path in (folder / OUTLINE_FILE, *(folder / "sections" / f"{n}.tex" for n in (sections or names))):
            paper_files.check_file(folder, path, paper=paper.id)
        self._check_job_files(paper)  # the report and the AI-use ledger it writes
        self._template(toml).check()
        return toml

    def outline_view(self, paper_id: str) -> dict[str, Any]:
        """``outline.md`` (text), the grounded outline of ``outline.json`` when it belongs to that
        text, the status, and the open confirmation question of the writing job (if any). A linked
        ``outline.md`` is never shown (:class:`~orange_core.papers.errors.PaperFileLink`)."""
        from orange_core.papers.outline import OUTLINE_JSON
        from orange_core.questions import QuestionService

        paper = self.get(paper_id)
        folder = self.paper_dir(paper)
        try:
            text = paper_files.read_text(folder, folder / OUTLINE_FILE, paper=paper.id)
        except OSError:
            text = ""
        structured: dict[str, Any] | None = None
        try:
            import json

            data = json.loads(paper_files.read_text(folder, folder / OUTLINE_JSON, paper=paper.id))
            if isinstance(data, dict) and data.get("source_sha256") == _sha(text.encode("utf-8")):
                structured = data.get("outline") if isinstance(data.get("outline"), dict) else None
        except (OSError, ValueError, PaperFileLink):  # a linked outline.json is not read
            structured = None
        question = outline_question(QuestionService(self.ws), paper.id)
        # a cancelled or archived paper: whether its outline was confirmed before it was set aside
        effective = self._effective_status(paper)
        return {
            "paper": paper.id,
            "status": paper.status,
            "file": f"{paper.dir}/{OUTLINE_FILE}",
            "markdown": text,
            "sha256": _sha(text.encode("utf-8")),
            "proposed_sha256": paper.outline_sha256,
            "confirmed": effective not in (PaperStatus.DRAFT, PaperStatus.OUTLINE_PENDING),
            # still the scaffold of `create`: nothing to confirm yet (confirm_outline refuses it)
            "scaffold": bool(text.strip()) and self._is_scaffold_outline(paper, text),
            "outline": structured,
            "question_id": question.id if question is not None else None,
        }

    #: Longest ``outline.md`` a client may save (characters).
    OUTLINE_MAX_CHARS = 200_000

    def save_outline(self, paper_id: str, markdown: str, *, expected_sha256: str) -> dict[str, Any]:
        """The user's own edit of ``outline.md`` from a client (the web paper page), allowed only
        before the outline is confirmed (``draft`` / ``outline_pending``; else
        ``papers.outline_not_pending``). ``expected_sha256`` is the SHA-256 of the text the edit was
        based on (:meth:`outline_view`): a stale one (a writing job proposed again, or the file was
        edited elsewhere) raises :class:`~orange_core.errors.ConflictError`. The file is the user's
        (no event: the confirmation records the SHA-256 of what is confirmed, and the writing job reads
        the file back and checks its claims again). The other direction is guarded by
        :meth:`propose_outline` (``expected_sha256``): a writing job never writes its proposal over an
        edit saved during its outliner call. Returns the outline view."""
        from orange_core.errors import ConflictError
        from orange_core.papers.errors import OutlineNotPending

        paper = self.get(paper_id)
        text = markdown.replace("\r\n", "\n")
        if len(text) > self.OUTLINE_MAX_CHARS:
            raise PaperConfigInvalid(
                "the outline is too long",
                details={"paper": paper.id, "errors": [{"loc": "outline.md", "msg": "too long"}]},
            )
        with self.ws.transaction():  # serialized with propose_outline of a writing job
            paper = self.get(paper.id)
            if paper.status not in (PaperStatus.DRAFT, PaperStatus.OUTLINE_PENDING):
                raise OutlineNotPending(
                    f"the outline of {paper.id} is confirmed: edit outline.md and run the writing job to revise it",
                    details={"paper": paper.id, "status": paper.status},
                )
            folder = self.paper_dir(paper)
            path = folder / OUTLINE_FILE
            try:  # a linked outline.md is refused (papers.file_link): never read, written or replaced
                current = paper_files.read_text(folder, path, paper=paper.id)
            except OSError:
                current = ""
            current_sha = _sha(current.encode("utf-8"))
            if current_sha != expected_sha256:
                raise ConflictError(
                    f"outline.md of {paper.id} changed since it was read",
                    details={"paper": paper.id, "expected_sha256": expected_sha256, "sha256": current_sha},
                )
            if text and not text.endswith("\n"):
                text += "\n"
            paper_files.write_text(folder, path, text, paper=paper.id)
        return self.outline_view(paper.id)

    def confirm_outline_answer(self, paper_id: str, *, actor: Actor) -> bool:
        """Apply a user's "confirm" answer to the outline question: ``confirm_outline`` when the
        outline still waits for it. Returns whether the status changed (an earlier confirmation, by
        the answer route or ``orange paper mark``, leaves nothing to do)."""
        paper = self.get(paper_id)
        if paper.status not in (PaperStatus.DRAFT, PaperStatus.OUTLINE_PENDING):
            return False
        try:
            self.mark(paper.id, PaperAction.CONFIRM_OUTLINE, actor=actor)
        except InvalidPaperTransition:
            if self.get(paper.id).status in (PaperStatus.DRAFT, PaperStatus.OUTLINE_PENDING):
                raise
            return False  # confirmed meanwhile (the answer route and the job apply the same answer)
        return True

    def propose_references(
        self,
        paper_id: str,
        proposals: Sequence[Mapping[str, Any]],
        *,
        job_id: str | None,
        actor: Actor,
        idem: str | None = None,
    ) -> list[dict[str, Any]]:
        """Record verified candidates for citations a section asked for (``paper.references_proposed``);
        ids ``RP1``, ``RP2`` … per paper. Nothing enters the library here. A second execution of the
        same step (``idem``) returns the proposals the first one recorded."""
        with self.ws.transaction():
            if idem and (earlier := self.ws.events.get_by_idem(idem)) is not None:
                recorded = earlier.data.get("proposals")
                return [dict(p) for p in recorded if isinstance(p, dict)] if isinstance(recorded, list) else []
            paper = self.get(paper_id)
            start = len(paper.reference_proposals)
            items = []
            for n, raw in enumerate(proposals, start=start + 1):
                items.append(
                    {
                        "id": f"RP{n}",
                        "description": str(raw.get("description") or "")[:200],
                        "reason": str(raw.get("reason") or "")[:300],
                        "section": raw.get("section"),
                        "candidates": [dict(c) for c in raw.get("candidates") or []][:5],
                    }
                )
            if not items:
                return []
            self.ws.commit(
                NewEvent(
                    type=pevents.PAPER_REFERENCES_PROPOSED,
                    actor=actor,
                    subject=paper.id,
                    data={"job_id": job_id, "proposals": items},
                    idem=idem,
                )
            )
        return items

    def _proposal(self, paper: Paper, proposal_id: str) -> dict[str, Any]:
        from orange_core.papers.errors import ReferenceProposalClosed, ReferenceProposalNotFound

        wanted = proposal_id.strip().upper()
        if wanted.isdigit():
            wanted = f"RP{int(wanted)}"
        item = next((p for p in paper.reference_proposals if p.get("id") == wanted), None)
        if item is None:
            raise ReferenceProposalNotFound(
                f"paper {paper.id} has no proposed reference {proposal_id}",
                details={"paper": paper.id, "proposal": proposal_id},
            )
        if item.get("status") != "pending":
            raise ReferenceProposalClosed(
                f"{wanted} was already {item.get('status')}",
                details={"paper": paper.id, "proposal": wanted, "status": item.get("status")},
            )
        return item

    def reference_proposals(self, paper_id: str, *, include_closed: bool = False) -> list[dict[str, Any]]:
        paper = self.get(paper_id)
        items = [dict(p) for p in paper.reference_proposals]
        return items if include_closed else [p for p in items if p.get("status") == "pending"]

    def accept_reference(
        self, paper_id: str, proposal_id: str, *, candidate: int = 1, actor: Actor
    ) -> dict[str, Any]:
        """Add candidate ``candidate`` (1-based) of a proposal to ``references/library.json`` with the
        verification the writing job recorded (no network); a later revision may cite it."""
        from orange_core.literature.model import Work
        from orange_core.literature.service import VerificationRecord
        from orange_core.papers.errors import ReferenceProposalNotFound

        paper = self.get(paper_id)
        item = self._proposal(paper, proposal_id)
        candidates = list(item.get("candidates") or [])
        if not 1 <= candidate <= len(candidates):
            raise ReferenceProposalNotFound(
                f"{item['id']} has no candidate {candidate}",
                details={"paper": paper.id, "proposal": item["id"], "candidate": candidate},
            )
        chosen = candidates[candidate - 1]
        try:
            work = Work.model_validate(chosen.get("work") or {})
            record = VerificationRecord.model_validate(chosen.get("verification") or {})
        except ValidationError as exc:
            raise ReferenceProposalNotFound(
                f"{item['id']} candidate {candidate} is not usable",
                details={"paper": paper.id, "proposal": item["id"], "candidate": candidate},
            ) from exc
        if not record.verified:
            raise ReferenceProposalNotFound(
                f"{item['id']} candidate {candidate} was not verified",
                details={"paper": paper.id, "proposal": item["id"], "candidate": candidate},
            )
        entry = Library.for_workspace(self.ws).add(work, verification=record)
        with self.ws.transaction():
            self._proposal(self.get(paper.id), item["id"])  # still pending
            self.ws.commit(
                NewEvent(
                    type=pevents.PAPER_REFERENCE_ACCEPTED,
                    actor=actor,
                    subject=paper.id,
                    data={
                        "proposal_id": item["id"],
                        "candidate": candidate,
                        "key": entry.key,
                        "citekey": entry.citekey,
                    },
                )
            )
        return {"proposal": item["id"], "citekey": entry.citekey, "key": entry.key, "citable": entry.citable}

    def dismiss_reference(self, paper_id: str, proposal_id: str, *, actor: Actor) -> dict[str, Any]:
        with self.ws.transaction():
            paper = self.get(paper_id)
            item = self._proposal(paper, proposal_id)
            self.ws.commit(
                NewEvent(
                    type=pevents.PAPER_REFERENCE_DISMISSED,
                    actor=actor,
                    subject=paper.id,
                    data={"proposal_id": item["id"]},
                )
            )
        return {"proposal": item["id"], "status": "dismissed"}


#: ``Question.stage`` of the writing job's outline question (one per paper).
OUTLINE_STAGE_PREFIX = "paper_outline:"


def outline_question(questions: Any, paper_id: str) -> Any:
    """The open outline-confirmation question of ``paper_id`` (``None`` if there is none)."""
    stage = OUTLINE_STAGE_PREFIX + paper_id
    for q in questions.list("open"):
        if q.stage == stage:
            return q
    return None
