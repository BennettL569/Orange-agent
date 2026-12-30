"""Writing package export (plan M1a node 2: "the writing stage first only exports a writing package").

A writing package is a self-contained, versioned folder (or zip) with everything a writer — a person
now, the M1b writing pipeline later — needs to draft a paper from one or more research points,
and nothing it must not use::

    manifest.json                   format, version, Orange version, created_at, points + revisions,
                                    venue, what was left out and why, SHA-256 of every other file
    README.md                       what is inside, how to use it, honesty notes (agent language)
    outline.md                      section skeleton from the paper-drafting skill for the paper type
    points/<id>/card.md, card.json  the research-point card (text, scores with rationale, conclusion,
                                    venue verdicts and gaps, critique, verification reviews,
                                    open questions and assumptions, linked runs and references)
    references/references.json      CSL-JSON subset of references/library.json: verified entries only,
                                    retracted ones never; each item keeps its verification record.
                                    Entries whose retraction status is unknown, or that carry an
                                    expression of concern, are included but flagged (manifest, cards,
                                    warnings)
    references/references.bib       BibTeX of the same entries
    references/excluded.json        retracted / unverified library entries, and works the points
                                    name that are not in the library yet
    evidence/runs.json              runs linked to the points (included, and void ones left out)
    evidence/<run>/run.json         the run's run.json, byte for byte (only a regular file inside the
                                    workspace that parses as a RunRecord; links are never followed)
    evidence/<run>/ledger.jsonl     the run's entries of results/ledger.jsonl
    venue/requirements.md, profile.json   target summary: scope, format / length, review criteria,
                                    evidence bar, AI-use policy

Never included (plan §5.1): third-party PDFs, extracted full texts, run artifacts, logs.

Rules: unknown points are refused (``point.not_found``); points that did not pass verification are
packed with a ``point_not_verified`` warning (``point_changed_unchecked`` when the card was changed
after its last check). The venue is ``venue`` if given (any profile id, else
``venues.not_found``), otherwise the primary target the points share, otherwise the project's primary
target. Building is pure (it reads the workspace state, the library, the ledger and the profiles;
the export date only decides which venue data are past their expiry date); writing never
overwrites anything: a folder is assembled under a temporary name and renamed, a zip is
written to a temporary file and renamed. The default destination is ``papers/packs/`` in the
workspace, which is git-ignored (packages are derived data).
"""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import tempfile
import zipfile
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import IO, TYPE_CHECKING, Any, Protocol

from orange_core import __version__ as ORANGE_VERSION
from orange_core.clock import utcnow
from orange_core.compute.record import RunRecord
from orange_core.errors import OrangeError, PermissionDenied
from orange_core.experiments.model import RunMark, RunSummary
from orange_core.experiments.service import ExperimentService
from orange_core.i18n import normalize_locale
from orange_core.ids import format_display_id
from orange_core.literature.identifiers import make_key, parse_identifier
from orange_core.literature.library import Library, LibraryEntry, render_bibtex
from orange_core.literature.service import IssueCode
from orange_core.papers.errors import (
    PackDestinationExists,
    PackDestinationInvalid,
    PackNoPoints,
    PackNotFound,
    PackTooManyPoints,
    PackWriteFailed,
)
from orange_core.papers.manifest import (
    PACK_FORMAT,
    PACK_VERSION,
    ExcludedReference,
    ExcludedRun,
    PackFile,
    PackManifest,
    PackPoint,
    PackReferences,
    PackRuns,
    PackSkill,
    PackVenue,
    PackWarning,
)
from orange_core.papers.render import (
    CardContext,
    PointNotes,
    render_card,
    render_outline,
    render_readme,
    render_venue,
)
from orange_core.points.model import ResearchPoint, ValidationKind, check_outdated
from orange_core.points.service import PointNotFound
from orange_core.points.states import PointStatus
from orange_core.questions.service import QuestionService
from orange_core.references.points import canonical_key, entry_keys, point_work_keys
from orange_core.shared_types import EvidenceType
from orange_core.venues.errors import VenueNotFound
from orange_core.venues.loader import VenueRegistry
from orange_core.venues.own import unconfirmed_fields
from orange_core.venues.schema import VenueProfile
from orange_core.workspace import PACKS_GITIGNORE_LINE

if TYPE_CHECKING:
    from orange_core.workspace import Workspace

__all__ = [
    "MAX_POINTS",
    "PACKS_GITIGNORE_LINE",
    "VERIFIED_STATUSES",
    "PackWriteResult",
    "WritingPack",
    "build_writing_pack",
    "default_pack_name",
    "export_writing_pack",
    "find_pack",
    "packs_dir",
    "resolve_destination",
    "write_pack",
]

log = logging.getLogger(__name__)

MAX_POINTS = 20
#: Statuses of points that passed verification.
VERIFIED_STATUSES: frozenset[PointStatus] = frozenset(
    {PointStatus.VERIFIED, PointStatus.SELECTED, PointStatus.IN_PROGRESS, PointStatus.COMPLETED}
)
SKILL_NAME = "paper-drafting"
MANIFEST_FILE = "manifest.json"
#: Fixed time stamp of zip members: the archive bytes depend on the content only (plus the manifest).
_ZIP_TIME = (1980, 1, 1, 0, 0, 0)
_PACK_NAME_RE = re.compile(r"^writing-pack-[A-Za-z0-9][A-Za-z0-9_-]{0,120}(\.zip)?$")
#: Largest ``run.json`` copied into a package (a real one is a few KiB).
MAX_RUN_JSON_BYTES = 4 * 1024 * 1024


@dataclass
class WritingPack:
    """A built package: ``files`` (path → bytes, without the manifest) and its ``manifest``."""

    name: str
    manifest: PackManifest
    files: dict[str, bytes]

    def manifest_bytes(self) -> bytes:
        return _json_bytes(self.manifest.model_dump(mode="json", exclude_none=True))

    def all_files(self) -> dict[str, bytes]:
        """Every file, ``manifest.json`` included, sorted by path."""
        out = dict(sorted(self.files.items()))
        out[MANIFEST_FILE] = self.manifest_bytes()
        return dict(sorted(out.items()))


@dataclass
class PackWriteResult:
    path: Path
    zip: bool
    files: int
    bytes: int


# ============================================================================================
# helpers
# ============================================================================================


def _json_bytes(data: Any) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _text_bytes(text: str) -> bytes:
    return text.encode("utf-8")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _catalog_locale(language: str) -> str:
    """Catalog locale of a BCP-47 language (``zh-Hans`` → ``zh-CN``; languages without a catalog
    fall back to English through :func:`orange_core.i18n.t`)."""
    return normalize_locale(language)


#: Shared with ``orange ref from-point`` (:mod:`orange_core.references.points`).
_work_keys = point_work_keys
_canonical = canonical_key
_entry_keys = entry_keys


def _pack_item(entry: LibraryEntry) -> dict[str, Any]:
    """The CSL item of a library entry as packed: without the link to the full text Orange fetched on
    this computer (third-party text never leaves it; ``docs/dev/REFERENCES.md``)."""
    item = dict(entry.csl)
    custom = item.get("custom")
    meta = custom.get("orange") if isinstance(custom, dict) else None
    if isinstance(custom, dict) and isinstance(meta, dict) and "fulltext" in meta:
        item["custom"] = {**custom, "orange": {k: v for k, v in meta.items() if k != "fulltext"}}
    return item


def _read_run_json(experiments: ExperimentService, run: RunSummary) -> tuple[bytes | None, str | None]:
    """``(bytes, None)`` of the run's ``run.json``, or ``(None, reason)`` when it may not be copied.

    The package is made to be shared, so it must never carry a file from outside the workspace (plan
    §5.17 item 6): the run folder must resolve inside the workspace, ``run.json`` itself must be a
    regular file opened without following a link (a collaborator can commit ``run.json`` as a link to
    ``~/.ssh/…``), and its bytes must parse as a :class:`~orange_core.compute.record.RunRecord`.
    Reasons: ``outside_workspace``, ``missing``, ``link``, ``not_a_file``, ``too_large``,
    ``invalid``, ``unreadable``."""
    try:
        folder = experiments.run_dir(run.id)
    except PermissionDenied:
        return None, "outside_workspace"
    path = folder / "run.json"
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    if not nofollow and path.is_symlink():  # platforms without O_NOFOLLOW (Windows)
        return None, "link"
    try:
        fd = os.open(path, os.O_RDONLY | nofollow | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    except FileNotFoundError:
        return None, "link" if path.is_symlink() else "missing"
    except OSError as exc:
        if exc.errno == errno.ELOOP or path.is_symlink():
            return None, "link"
        return None, "unreadable"
    try:
        with os.fdopen(fd, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                return None, "not_a_file"
            data = fh.read(MAX_RUN_JSON_BYTES + 1)
    except OSError:
        return None, "unreadable"
    if len(data) > MAX_RUN_JSON_BYTES:
        return None, "too_large"
    try:
        RunRecord.model_validate_json(data)
    except ValueError:
        return None, "invalid"
    return data, None


def _retraction_flags(entry: LibraryEntry) -> tuple[bool, bool]:
    """``(retraction_unknown, concern)`` of a citable entry. Unknown: no service could say whether it
    was retracted (no DOI, a DOI no service knows, or a check that was not possible); concern: the
    publisher issued an expression of concern. Neither blocks the citation gate."""
    codes = {issue.code for issue in (entry.verification.issues if entry.verification else [])}
    unknown = entry.retracted is None or IssueCode.RETRACTION_UNCHECKED in codes
    return unknown, IssueCode.EXPRESSION_OF_CONCERN in codes


def _user_inputs_json(data: dict[str, Any]) -> dict[str, Any]:
    """``user_inputs`` for ``card.json``: the papers the user gave are kept only as canonical work keys
    (``doi:…``, ``arxiv:…``). Anything else — typically a local PDF path, which names the user's
    account and folders — is left out and counted in ``papers_omitted``."""
    out = dict(data)
    keys: list[str] = []
    omitted = 0
    for paper in data.get("papers") or []:
        parsed = parse_identifier(str(paper))
        key: str | None = None
        if parsed is not None:
            try:
                key = make_key(parsed[0], parsed[1])
            except Exception:
                key = None
        if key is None:
            omitted += 1
        elif key not in keys:
            keys.append(key)
    out["papers"] = keys
    if omitted:
        out["papers_omitted"] = omitted
    return out


def default_pack_name(point_ids: Sequence[str], now: datetime) -> str:
    """``writing-pack-P0007-P0012-20261128-120000`` (at most three ids, then ``-and-<n>-more``)."""
    ids = list(point_ids)
    head = "-".join(ids[:3])
    if len(ids) > 3:
        head += f"-and-{len(ids) - 3}-more"
    return f"writing-pack-{head}-{now.strftime('%Y%m%d-%H%M%S')}"


def packs_dir(ws: Workspace) -> Path:
    """``papers/packs/`` of the workspace (default destination; git-ignored)."""
    return ws.paths.papers / "packs"


_POINT_ID_RE = re.compile(r"^[Pp]?0*(\d+)$")


def _normalize_ids(point_ids: Iterable[str]) -> list[str]:
    """``7`` / ``p7`` / ``P0007`` → ``P0007`` (order kept, duplicates removed; other text unchanged)."""
    out: list[str] = []
    for raw in point_ids:
        text = str(raw).strip()
        match = _POINT_ID_RE.match(text)
        pid = format_display_id("P", int(match.group(1))) if match and int(match.group(1)) > 0 else text
        if pid and pid not in out:
            out.append(pid)
    return out


# ============================================================================================
# building
# ============================================================================================


def _pick_venue(
    ws: Workspace, registry: VenueRegistry, points: Sequence[ResearchPoint], venue: str | None
) -> tuple[VenueProfile | None, str | None]:
    if venue:
        if not registry.has(venue):
            raise VenueNotFound(f"no venue or tier profile {venue!r}", details={"venue": venue, "id": venue})
        return registry.get(venue), "option"
    primaries = {p.primary_venue for p in points if p.primary_venue}
    if len(primaries) == 1:
        ref = next(iter(primaries))
        if registry.has(ref):
            return registry.get(ref), "points"
    for target in ws.config.venues.targets:
        if target.priority == "primary" and registry.has(target.id):
            return registry.get(target.id), "target"
    return None, None


def _paper_type(points: Sequence[ResearchPoint], runs: Mapping[str, Sequence[str]]) -> str:
    for p in points:
        if p.evidence_type is EvidenceType.EXPERIMENT or p.validation.kind is ValidationKind.EXPERIMENT:
            return "empirical"
        if runs.get(p.id):
            return "empirical"
    return "theoretical"


def _skill_info() -> PackSkill:
    from orange_core.skills.loader import builtin_skills_dir, parse_skill_md

    root = builtin_skills_dir()
    if root is None or not (root / SKILL_NAME / "SKILL.md").is_file():
        return PackSkill(name=SKILL_NAME)
    version: str | None = None
    try:
        version = parse_skill_md(root / SKILL_NAME).skill_version
    except Exception as exc:  # a broken skill never blocks an export
        log.warning("cannot read the %s skill: %s", SKILL_NAME, exc)
    digest: str | None = None
    try:
        sums = json.loads((root / "SHA256SUMS.json").read_text(encoding="utf-8"))
        digest = (sums.get("skills") or {}).get(SKILL_NAME)
    except (OSError, ValueError):
        digest = None
    return PackSkill(name=SKILL_NAME, version=version, sha256=digest)


def _profile_json(profile: VenueProfile) -> dict[str, Any]:
    """The part of a profile a writer needs (no weights, exemplars or field provenance)."""
    keep = (
        "id",
        "kind",
        "profile_version",
        "name",
        "venue_type",
        "discipline",
        "systems",
        "scope",
        "article_types",
        "contribution_types",
        "length",
        "template",
        "languages",
        "review_criteria",
        "evidence_bar",
        "ai_policy",
        "warnings",
        "disclaimer",
    )
    data = profile.model_dump(mode="json", exclude_none=True)
    return {k: data[k] for k in keep if k in data}


def _point_card_json(
    point: ResearchPoint, notes: PointNotes, verified: bool, locale: str
) -> dict[str, Any]:
    from orange_core.points.views import conclusion_text

    data = point.model_dump(mode="json", exclude_none=True)
    keep = (
        "id",
        "revision",
        "slug",
        "origin",
        "title",
        "problem",
        "hypothesis",
        "motivation",
        "method",
        "claimed_delta",
        "validation",
        "resources",
        "risks",
        "closest_work",
        "scores",
        "rigor",
        "rubric_version",
        "venue_fit",
        "outdated_verdicts",
        "outdated_reasons",
        "primary_venue",
        "evidence_type",
        "experiment_evidence",
        "reasoning_check",
        "reasoning_reviews",
        "revisions",
        "refuted_by",
        "ethics_block",
        "conclusion",
        "status",
        "stage",
        "user_inputs",
        "updated_at",
    )
    out: dict[str, Any] = {k: data[k] for k in keep if k in data}
    if isinstance(out.get("user_inputs"), dict):
        out["user_inputs"] = _user_inputs_json(out["user_inputs"])
    evidence = point.experiment_evidence
    if evidence is not None and not evidence.valid:
        # numbers of invalid evidence must not reach a paper; the package only says that it is invalid
        kept = ("void_runs", "card_changed", "recorded_at")
        out["experiment_evidence"] = {"valid": False, **{k: data["experiment_evidence"].get(k) for k in kept}}
    elif evidence is not None:
        out["experiment_evidence"] = {"valid": True, **data["experiment_evidence"]}
    out["verified"] = verified
    out["flags"] = {
        "stale": point.flags.stale,
        "stale_reasons": list(point.flags.stale_reasons),
        "needs_input": point.flags.needs_input,
    }
    out["conclusion_text"] = conclusion_text(point, locale)
    out["provenance"] = {"models": list(point.provenance.models), "prompts": list(point.provenance.prompts)}
    out["open_questions"] = [
        {"id": q.id, "text": q.text, "category": q.category.value, "blocking": q.blocking, "why": q.why}
        for q in notes.questions
    ]
    out["assumptions"] = [
        {"id": a.id, "text": a.text, "category": a.category.value, "basis": a.basis.model_dump(mode="json")}
        for a in notes.assumptions
    ]
    out["runs"] = list(notes.runs)
    out["references"] = list(notes.references)
    out["references_retraction_unknown"] = list(notes.retraction_unknown)
    out["references_concern"] = list(notes.concerns)
    out["uncitable_works"] = list(notes.uncitable)
    return out


def build_writing_pack(
    ws: Workspace,
    point_ids: Iterable[str],
    *,
    venue: str | None = None,
    venues: VenueRegistry | None = None,
    now: datetime | None = None,
) -> WritingPack:
    """Build the package of ``point_ids`` in memory (see the module docstring)."""
    ids = _normalize_ids(point_ids)
    if not ids:
        raise PackNoPoints("a writing package needs at least one research point", details={})
    if len(ids) > MAX_POINTS:
        raise PackTooManyPoints(
            f"a writing package takes at most {MAX_POINTS} research points",
            details={"max": MAX_POINTS, "count": len(ids)},
        )
    state = ws.state.points
    points: list[ResearchPoint] = []
    for pid in ids:
        point = state.get(pid)
        if point is None:
            raise PointNotFound(f"research point {pid} does not exist", details={"point_id": pid})
        points.append(point.model_copy(deep=True))
    now = now or utcnow()
    language = ws.config.locale.agent_language
    locale = _catalog_locale(language)
    registry = venues or VenueRegistry.for_workspace(ws)
    profile, venue_source = _pick_venue(ws, registry, points, venue)

    warnings: list[PackWarning] = []
    # "verified" was said of the text before a revision or an edit, not of the card packed here; a point
    # that was selected since is no different
    unchecked = {
        p.id
        for p in points
        if p.status in VERIFIED_STATUSES and p.evidence_type is EvidenceType.REASONING and check_outdated(p)
    }
    verified = {p.id: p.status in VERIFIED_STATUSES and p.id not in unchecked for p in points}
    for p in points:
        if p.id in unchecked:
            warnings.append(PackWarning(code="point_changed_unchecked", point_id=p.id))
        elif not verified[p.id]:
            warnings.append(PackWarning(code="point_not_verified", point_id=p.id, detail=p.status.value))
        if p.flags.stale:
            warnings.append(PackWarning(code="point_stale", point_id=p.id))
        if p.flags.needs_input:
            warnings.append(PackWarning(code="point_needs_input", point_id=p.id))

    # --- questions and assumptions
    questions = QuestionService(ws)
    notes: dict[str, PointNotes] = {p.id: PointNotes() for p in points}
    for p in points:
        open_q = questions.list("open", point_id=p.id)
        notes[p.id].questions = sorted(open_q, key=lambda q: (not q.blocking, q.id))
        notes[p.id].assumptions = list(questions.list_assumptions(point_id=p.id))

    files: dict[str, bytes] = {}

    # --- evidence: linked runs, void ones left out
    experiments = ExperimentService(ws)
    included_runs: list[str] = []
    excluded_runs: list[ExcludedRun] = []
    runs_index: list[dict[str, Any]] = []
    runs_by_point: dict[str, list[str]] = {p.id: [] for p in points}
    for p in points:
        for run in sorted(experiments.list_runs(point_id=p.id), key=lambda r: r.id):
            if run.mark is RunMark.VOID:
                excluded_runs.append(ExcludedRun(id=run.id, point_id=p.id, reason="void"))
                continue
            record, problem = _read_run_json(experiments, run)
            if problem is not None:
                log.warning("run %s: run.json left out of the writing package (%s)", run.id, problem)
                warnings.append(PackWarning(code="run_json_unreadable", point_id=p.id, detail=run.id))
            ledger = [e.model_dump(mode="json", exclude_none=True) for e in experiments.ledger(run_id=run.id)]
            if record is not None:
                files[f"evidence/{run.id}/run.json"] = record
            files[f"evidence/{run.id}/ledger.jsonl"] = "".join(
                json.dumps(e, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n" for e in ledger
            ).encode("utf-8")
            included_runs.append(run.id)
            runs_by_point[p.id].append(run.id)
            notes[p.id].runs.append(run.id)
            runs_index.append(
                {
                    "id": run.id,
                    "point_id": p.id,
                    "experiment_id": run.experiment_id,
                    "mark": run.mark.value,
                    "status": run.status,
                    "provenance": run.provenance,
                    "missing_provenance": list(run.missing_provenance),
                    "metrics": dict(sorted(run.metrics.items())),
                    "ledger_entries": len(ledger),
                    "run_json": record is not None,
                    **({"run_json_problem": problem} if problem is not None else {}),
                }
            )
            if run.provenance != "complete":
                warnings.append(PackWarning(code="run_provenance_partial", point_id=p.id, detail=run.id))
    files["evidence/runs.json"] = _json_bytes(
        {
            "included": runs_index,
            "excluded": [e.model_dump(mode="json", exclude_none=True) for e in excluded_runs],
        }
    )

    # --- references: verified and not retracted only
    library = Library.for_workspace(ws)
    entries = library.list()
    wanted: dict[str, dict[str, Any]] = {}
    for p in points:
        for key, title in _work_keys(p).items():
            slot = wanted.setdefault(key, {"title": title, "points": []})
            slot["title"] = slot["title"] or title
            if p.id not in slot["points"]:
                slot["points"].append(p.id)
    found: set[str] = set()
    included_items: list[dict[str, Any]] = []
    excluded_refs: list[ExcludedReference] = []
    point_refs: dict[str, list[str]] = {p.id: [] for p in points}
    point_uncitable: dict[str, list[str]] = {p.id: [] for p in points}
    retraction_unknown: list[str] = []
    concerns: list[str] = []
    for entry in sorted(entries, key=lambda e: e.citekey.casefold()):
        keys = _entry_keys(entry)
        linked = sorted({pid for k in keys & set(wanted) for pid in wanted[k]["points"]})
        found |= keys & set(wanted)
        if not entry.citable:
            reason = "retracted" if entry.retracted is True else "unverified"
            excluded_refs.append(
                ExcludedReference(citekey=entry.citekey, key=entry.key, title=entry.title, reason=reason, points=linked)
            )
            for pid in linked:
                point_uncitable[pid].append(entry.citekey)
            continue
        included_items.append(_pack_item(entry))
        unknown, concern = _retraction_flags(entry)
        if unknown:
            retraction_unknown.append(entry.citekey)
        if concern:
            concerns.append(entry.citekey)
        for pid in linked:
            point_refs[pid].append(entry.citekey)
            if unknown:
                notes[pid].retraction_unknown.append(entry.citekey)
            if concern:
                notes[pid].concerns.append(entry.citekey)
    for key in sorted(set(wanted) - found):
        slot = wanted[key]
        excluded_refs.append(
            ExcludedReference(key=key, title=slot["title"], reason="not_in_library", points=list(slot["points"]))
        )
        for pid in slot["points"]:
            point_uncitable[pid].append(key)
    for p in points:
        notes[p.id].references = point_refs[p.id]
        notes[p.id].uncitable = point_uncitable[p.id]
    if not included_items:
        warnings.append(PackWarning(code="no_references"))
    if retraction_unknown:
        warnings.append(PackWarning(code="reference_retraction_unknown", detail=", ".join(retraction_unknown)))
    if concerns:
        warnings.append(PackWarning(code="reference_concern", detail=", ".join(concerns)))
    files["references/references.json"] = _json_bytes(included_items)
    files["references/references.bib"] = _text_bytes(
        render_bibtex(included_items, header=_BIB_HEADER) if included_items else _BIB_HEADER
    )
    files["references/excluded.json"] = _json_bytes(
        [e.model_dump(mode="json", exclude_none=True) for e in excluded_refs]
    )

    # --- venue
    pack_venue: PackVenue | None = None
    if profile is None:
        warnings.append(PackWarning(code="no_venue"))
    else:
        outdated = sorted(registry.expired(now.date()).get(profile.id, []))
        if outdated:
            warnings.append(PackWarning(code="venue_data_outdated", detail=", ".join(outdated)))
        layer = registry.entry(profile.id).layer
        unconfirmed = unconfirmed_fields(profile) if layer != "builtin" else []
        files["venue/requirements.md"] = _text_bytes(
            render_venue(
                profile, locale=locale, outdated=outdated, own=layer != "builtin", unconfirmed=unconfirmed
            )
        )
        files["venue/profile.json"] = _json_bytes(_profile_json(profile))
        pack_venue = PackVenue(
            id=profile.id,
            profile_version=profile.profile_version,
            kind=profile.kind.value,
            name=profile.name.zh if locale.startswith("zh") and profile.name.zh else profile.name.en,
            source=venue_source or "option",
            outdated=outdated,
            layer=layer,
            unconfirmed=unconfirmed,
        )

    # --- cards
    venue_id = profile.id if profile is not None else None
    for p in points:
        base = f"points/{p.id}"
        files[f"{base}/card.md"] = _text_bytes(render_card(p, notes[p.id], CardContext(locale=locale, venue_id=venue_id)))
        files[f"{base}/card.json"] = _json_bytes(_point_card_json(p, notes[p.id], verified[p.id], locale))

    paper_type = _paper_type(points, runs_by_point)
    skill = _skill_info()
    files["outline.md"] = _text_bytes(
        render_outline(
            locale=locale,
            points=points,
            paper_type=paper_type,
            venue=profile,
            references=[str(item["id"]) for item in included_items],
            runs=runs_by_point,
            skill_version=skill.version,
        )
    )
    files["README.md"] = _text_bytes(
        render_readme(
            locale=locale,
            points=points,
            notes=notes,
            verified=verified,
            warnings=[w.model_dump(mode="json") for w in warnings],
            venue_name=f"{pack_venue.name} ({pack_venue.id})" if pack_venue else None,
            references=len(included_items),
            excluded_references=len(excluded_refs),
            runs=len(included_runs),
            excluded_runs=len(excluded_runs),
            orange_version=ORANGE_VERSION,
            pack_format=PACK_FORMAT,
            pack_version=PACK_VERSION,
            paper_type=paper_type,
        )
    )

    files = dict(sorted(files.items()))
    manifest = PackManifest(
        orange_version=ORANGE_VERSION,
        created_at=now,
        workspace_id=ws.id,
        language=language,
        paper_language=ws.config.locale.paper_language,
        paper_type=paper_type,  # type: ignore[arg-type]
        points=[
            PackPoint(
                id=p.id,
                revision=p.revision,
                title=p.title,
                status=p.status.value,
                evidence_type=p.evidence_type.value if p.evidence_type else None,
                verified=verified[p.id],
                dir=f"points/{p.id}",
            )
            for p in points
        ],
        venue=pack_venue,
        references=PackReferences(
            included=[str(i["id"]) for i in included_items],
            excluded=excluded_refs,
            retraction_unknown=retraction_unknown,
            concerns=concerns,
        ),
        runs=PackRuns(included=included_runs, excluded=excluded_runs),
        skill=skill,
        warnings=warnings,
        files=[PackFile(path=path, sha256=_sha256(data), bytes=len(data)) for path, data in files.items()],
    )
    return WritingPack(name=default_pack_name(ids, now), manifest=manifest, files=files)


_BIB_HEADER = (
    "% references.bib - part of an Orange writing package: the verified entries of\n"
    "% references/library.json that are not known to be retracted (manifest.json lists those whose\n"
    "% retraction status is unknown). Cite only these keys; regenerate the package instead of editing.\n"
)


# ============================================================================================
# writing
# ============================================================================================


def _internal_dirs(ws: Workspace) -> list[Path]:
    return [ws.paths.dot_orange.resolve(), ws.paths.cache_dir.resolve(), (ws.root / ".git").resolve()]


@dataclass(frozen=True)
class PackErrors:
    """The error classes of an export package's destination and write (the writing package's by
    default; ``orange_core.repro`` passes its own)."""

    invalid: type[OrangeError] = PackDestinationInvalid
    exists: type[OrangeError] = PackDestinationExists
    failed: type[OrangeError] = PackWriteFailed


WRITING_PACK_ERRORS = PackErrors()


def resolve_destination(
    ws: Workspace,
    out: str | os.PathLike[str] | None,
    name: str,
    *,
    as_zip: bool,
    default_dir: Path | None = None,
    errors: PackErrors = WRITING_PACK_ERRORS,
) -> Path:
    """Where the package goes: ``papers/packs/<name>[.zip]`` by default (``default_dir`` for other
    packages); ``out`` must be absolute (``~`` allowed). An existing folder ``out`` receives
    ``<name>[.zip]`` inside it. Refused: a destination inside the workspace's ``.orange``,
    ``.orange-cache`` or ``.git``, a missing parent folder, and anything that already exists."""
    file_name = f"{name}.zip" if as_zip else name
    if out is None or str(out) == "":
        directory = default_dir if default_dir is not None else packs_dir(ws)
        directory.mkdir(parents=True, exist_ok=True)
        dest = directory / file_name
    else:
        raw = Path(os.path.expanduser(str(out)))
        if not raw.is_absolute():
            raise errors.invalid(
                "the destination must be an absolute path", details={"path": str(out), "reason": "not_absolute"}
            )
        dest = raw / file_name if raw.is_dir() else raw
    parent = dest.parent
    if not parent.is_dir():
        raise errors.invalid(
            f"the folder {parent} does not exist", details={"path": str(dest), "reason": "parent_missing"}
        )
    real_parent = parent.resolve()
    for internal in _internal_dirs(ws):
        if real_parent == internal or internal in real_parent.parents:
            raise errors.invalid(
                "a package cannot go into Orange's internal folders",
                details={"path": str(dest), "reason": "internal"},
            )
    dest = real_parent / dest.name
    if dest.exists() or dest.is_symlink():
        raise errors.exists(f"{dest} already exists", details={"path": str(dest)})
    return dest


class _Package(Protocol):
    def all_files(self) -> dict[str, bytes]: ...


class _StreamPackage(Protocol):
    """A package whose members are produced lazily: ``(path, chunks)`` in the order they are written,
    each chunk iterator yielding the member's bytes (the reproduction package streams this way)."""

    def iter_files(self) -> Iterator[tuple[str, Iterator[bytes]]]: ...


def _write_zip(fh: IO[bytes], members: Iterable[tuple[str, Iterator[bytes]]], top: str) -> tuple[int, int]:
    """The package as a zip with one top folder, written straight into ``fh`` (no second copy of the
    package in memory); fixed dates and modes, so the same files give the same bytes. Returns the number
    of members and the total uncompressed bytes."""
    count = 0
    total = 0
    with zipfile.ZipFile(fh, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path, chunks in members:
            info = zipfile.ZipInfo(f"{top}/{path}", date_time=_ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            with zf.open(info, "w") as entry:
                for chunk in chunks:
                    entry.write(chunk)
                    total += len(chunk)
            count += 1
    return count, total


def write_pack(
    pack: _Package | _StreamPackage, dest: Path, *, as_zip: bool, errors: PackErrors = WRITING_PACK_ERRORS
) -> PackWriteResult:
    """Write ``pack`` to ``dest`` (folder, or zip with one top folder named after the destination).
    A pack with ``iter_files()`` is streamed member by member (bounded memory); anything else is written
    from ``all_files()`` in memory.

    Never overwrites: the result appears under its final name only when complete."""
    if dest.exists() or dest.is_symlink():
        raise errors.exists(f"{dest} already exists", details={"path": str(dest)})
    stream = getattr(pack, "iter_files", None)
    members: Iterable[tuple[str, Iterator[bytes]]]
    if stream is not None:
        members = stream()
    else:
        members = [(path, iter((data,))) for path, data in pack.all_files().items()]  # type: ignore[union-attr]
    files = 0
    total = 0
    try:
        if as_zip:
            top = dest.name[:-4] if dest.name.endswith(".zip") else dest.name
            fd, tmp = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp", dir=dest.parent)
            try:
                with os.fdopen(fd, "wb") as fh:
                    files, total = _write_zip(fh, members, top)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.chmod(tmp, 0o644)
                _rename_new(Path(tmp), dest, errors)
            except BaseException:
                Path(tmp).unlink(missing_ok=True)
                raise
        else:
            tmp_dir = Path(tempfile.mkdtemp(prefix=f".{dest.name}.", suffix=".tmp", dir=dest.parent))
            try:
                for path, chunks in members:
                    target = tmp_dir / path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with open(target, "wb") as fh:
                        for chunk in chunks:
                            fh.write(chunk)
                            total += len(chunk)
                    files += 1
                os.chmod(tmp_dir, 0o755)
                _rename_new(tmp_dir, dest, errors)
            except BaseException:
                shutil.rmtree(tmp_dir, ignore_errors=True)
                raise
    except (OrangeError, PermissionDenied):
        raise
    except OSError as exc:
        raise errors.failed(
            f"cannot write the package to {dest}: {exc.strerror or exc}",
            details={"path": str(dest), "reason": "no_space" if exc.errno == 28 else "write_failed"},
        ) from exc
    return PackWriteResult(path=dest, zip=as_zip, files=files, bytes=total)


def _rename_new(src: Path, dest: Path, errors: PackErrors = WRITING_PACK_ERRORS) -> None:
    """Rename ``src`` to ``dest`` unless ``dest`` appeared meanwhile (never replaces it)."""
    if dest.exists() or dest.is_symlink():
        raise errors.exists(f"{dest} already exists", details={"path": str(dest)})
    os.rename(src, dest)


def export_writing_pack(
    ws: Workspace,
    point_ids: Iterable[str],
    *,
    venue: str | None = None,
    out: str | os.PathLike[str] | None = None,
    as_zip: bool = False,
    venues: VenueRegistry | None = None,
    now: datetime | None = None,
) -> tuple[WritingPack, PackWriteResult]:
    """Build and write a package; the default destination is ``papers/packs/`` (git-ignored)."""
    pack = build_writing_pack(ws, point_ids, venue=venue, venues=venues, now=now)
    dest = resolve_destination(ws, out, pack.name, as_zip=as_zip)
    if out is None:
        ws.ensure_writable()
        _ensure_ignored(ws)
    return pack, write_pack(pack, dest, as_zip=as_zip)


def _ensure_ignored(ws: Workspace) -> None:
    from orange_core.workspace import ensure_gitignore_line

    try:
        ensure_gitignore_line(ws.paths.gitignore, PACKS_GITIGNORE_LINE)
    except OSError as exc:
        log.warning("cannot add %s to .gitignore: %s", PACKS_GITIGNORE_LINE, exc)


def find_pack(ws: Workspace, name: str) -> Path:
    """A zip package in ``papers/packs/`` by file name (download); refuses other names and links."""
    if not _PACK_NAME_RE.match(name) or not name.endswith(".zip"):
        raise PackNotFound(f"no writing package {name!r}", details={"name": name})
    root = packs_dir(ws)
    path = root / name
    if path.is_symlink() or not path.is_file():
        raise PackNotFound(f"no writing package {name!r}", details={"name": name})
    real = path.resolve()
    if real.parent != root.resolve():
        raise PackNotFound(f"no writing package {name!r}", details={"name": name})
    return real
