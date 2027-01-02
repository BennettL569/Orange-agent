"""Figure provenance (plan §5.1 ``results/figures/`` with ``.provenance.json``, §5.11, D11c).

Research figures may never be produced by generative models: figures come from **code over the
ledger**. Every figure a paper includes (``\\includegraphics``) needs a provenance file next to it —
``<file>.provenance.json`` (``acc.pdf.provenance.json``) or ``<stem>.provenance.json`` — that says how
it was made::

    {"schema_version": 1, "generator": "code", "script": "analysis/plot_acc.py",
     "ledger_entries": ["led_01…"], "runs": ["R0003"], "sha256": "<SHA-256 of the image file>"}

``generator`` is ``code`` (a plotting script; ``script`` required) or ``author`` (an illustration the
human author made, e.g. a hand-drawn overview diagram). A ``code`` figure must name at least one
ledger entry or run it was drawn from, and each must exist and not be void (:class:`FigureInputs`):
figures come from code **over the ledger**. Any other generator — a generative image model under
whatever name — is refused, and so is a missing or unreadable provenance file or one whose
``sha256`` does not match the image (the figure changed after its provenance was written).
:func:`write_provenance` is the only way Orange records a figure: from code, with its ledger inputs.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from orange_core.clock import utcnow
from orange_core.experiments.model import LedgerEntry, RunSummary
from orange_core.papers import files as paper_files

__all__ = [
    "CHART_TEXT_PT",
    "CHART_WIDTHS_MM",
    "FigureFinding",
    "FigureInputs",
    "FigureProvenance",
    "check_figure",
    "provenance_path",
    "script_not_shared",
    "write_provenance",
]

MAX_PROVENANCE_BYTES = 1024 * 1024
#: The narrowest and the widest chart that Orange draws (:mod:`orange_core.results.charts`), and the size of the
#: numbers and names in it.
CHART_WIDTHS_MM = (60, 200)
CHART_TEXT_PT = 7.0
#: Generator names that mean "a generative model made the image" (refused with their own code).
_GENERATIVE_HINTS = (
    "ai", "gen", "diffusion", "dall", "midjourney", "imagen", "firefly", "gpt", "model", "llm",
    "stable", "flux", "sora", "gemini", "claude", "qwen", "kling", "wan",
)  # fmt: skip


@dataclass(frozen=True)
class FigureInputs:
    """What a figure may be drawn from: the workspace's runs (id → mark) and ledger entries (id → run)."""

    runs: Mapping[str, str] = field(default_factory=dict)
    entries: Mapping[str, str] = field(default_factory=dict)

    @classmethod
    def of(cls, runs: Iterable[RunSummary], entries: Iterable[LedgerEntry]) -> FigureInputs:
        """From the workspace's runs and ledger entries (``ExperimentService``)."""
        return cls(runs={r.id: r.mark.value for r in runs}, entries={e.id: e.run_id for e in entries})

    def problem(self, ledger_entries: Iterable[str], runs: Iterable[str]) -> str | None:
        """Why the inputs are not a valid ledger link (``no_ledger_link``, ``unknown_run``,
        ``void_run``, ``unknown_entry``), or ``None``."""
        entries = list(ledger_entries)
        run_ids = list(runs)
        if not entries and not run_ids:
            return "no_ledger_link"
        for run in run_ids:
            mark = self.runs.get(run)
            if mark is None:
                return "unknown_run"
            if mark == "void":
                return "void_run"
        for entry in entries:
            run = self.entries.get(entry)
            if run is None:
                return "unknown_entry"
            if self.runs.get(run) == "void":
                return "void_run"
        return None


class FigureProvenance(BaseModel):
    model_config = ConfigDict(extra="allow")

    schema_version: int = 1
    generator: Literal["code", "author"]
    script: str | None = Field(default=None, max_length=500)
    ledger_entries: list[str] = Field(default_factory=list)
    runs: list[str] = Field(default_factory=list)
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    created_at: datetime | None = None
    note: str | None = Field(default=None, max_length=2000)


class FigureFinding(BaseModel):
    figure: str
    """The path as written in ``\\includegraphics``."""
    code: Literal[
        "figure_provenance_missing",
        "figure_provenance_invalid",
        "figure_provenance_mismatch",
        "figure_generated",
    ]
    detail: str | None = None


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


#: Workspace folders a figure's script may never come from: Orange's internals, version history, the
#: fetched / uploaded third-party texts (they must not leave the computer) and the registered datasets
#: (shared through their manifest, never as a "script").
_NOT_SHARED_PREFIXES: tuple[tuple[str, ...], ...] = (
    (".orange",),
    (".orange-cache",),
    ("references", "pdf"),
    ("references", "parsed"),
    ("data",),
)


def script_not_shared(script: str) -> bool:
    """A figure's ``script`` (workspace-relative) lies in a folder that is never shared: ``.orange/``,
    ``.orange-cache/``, ``references/pdf/``, ``references/parsed/``, ``data/`` or any ``.git/`` (reproduction
    packages leave it out; registering a figure refuses it). Letter case and Unicode look-alikes do not
    matter: macOS and Windows open ``DATA/`` and ``reference\u017f/`` as ``data/`` and ``references/``."""
    text = unicodedata.normalize("NFKC", script.strip()).casefold().replace("\\", "/")
    parts = tuple(p for p in text.split("/") if p not in ("", "."))
    if ".git" in parts:
        return True
    return any(parts[: len(prefix)] == prefix for prefix in _NOT_SHARED_PREFIXES)


def provenance_path(image: Path) -> Path | None:
    """The provenance file of ``image`` (``<file>.provenance.json``, else ``<stem>.provenance.json``)."""
    for candidate in (
        image.with_name(image.name + ".provenance.json"),
        image.with_name(image.stem + ".provenance.json"),
    ):
        if candidate.is_file():
            return candidate
    return None


def check_figure(
    written: str, image: Path, *, inputs: FigureInputs, image_bytes: bytes | None = None
) -> FigureFinding | None:
    """``None`` when ``image`` has a valid provenance from code over the ledger (or the author), else
    the problem. ``image_bytes``: the image as already read (the build checks and copies the same bytes)."""
    prov = provenance_path(image)
    if prov is None:
        return FigureFinding(figure=written, code="figure_provenance_missing")
    try:
        raw = prov.read_bytes()
        if len(raw) > MAX_PROVENANCE_BYTES:
            return FigureFinding(figure=written, code="figure_provenance_invalid", detail="too_large")
        data = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError):
        return FigureFinding(figure=written, code="figure_provenance_invalid", detail="unreadable")
    if not isinstance(data, dict):
        return FigureFinding(figure=written, code="figure_provenance_invalid", detail="not_an_object")
    generator = str(data.get("generator") or "").strip().casefold()
    if generator not in ("code", "author"):
        if any(hint in generator for hint in _GENERATIVE_HINTS):
            return FigureFinding(figure=written, code="figure_generated", detail=generator[:60])
        return FigureFinding(figure=written, code="figure_provenance_invalid", detail="generator")
    try:
        record = FigureProvenance.model_validate(data)
    except ValidationError as exc:
        field = ".".join(str(p) for p in exc.errors()[0]["loc"]) if exc.errors() else "?"
        return FigureFinding(figure=written, code="figure_provenance_invalid", detail=field)
    if record.generator == "code" and not record.script:
        return FigureFinding(figure=written, code="figure_provenance_invalid", detail="script")
    if record.generator == "code":
        problem = inputs.problem(record.ledger_entries, record.runs)
        if problem is not None:
            return FigureFinding(figure=written, code="figure_provenance_invalid", detail=f"ledger_{problem}")
    try:
        actual = hashlib.sha256(image_bytes).hexdigest() if image_bytes is not None else _sha256(image)
    except OSError:
        return FigureFinding(figure=written, code="figure_provenance_invalid", detail="unreadable")
    if record.sha256 != actual:
        return FigureFinding(figure=written, code="figure_provenance_mismatch")
    return None


#: Fields of :class:`FigureProvenance` that ``extra`` may not replace.
_CORE_FIELDS = frozenset(FigureProvenance.model_fields)


def write_provenance(
    image: Path,
    *,
    script: str,
    ledger_entries: list[str],
    runs: list[str],
    inputs: FigureInputs,
    note: str | None = None,
    generator: Literal["code", "author"] = "code",
    extra: Mapping[str, Any] | None = None,
) -> Path:
    """Record that ``image`` was produced by ``script`` from the given ledger entries and runs (the
    figure path of plan §5.11: figures come from code over the ledger). Returns the provenance file;
    raises :class:`~orange_core.papers.errors.FigureInputsInvalid` when the ledger link is missing,
    unknown or void, :class:`~orange_core.papers.errors.PaperFileLink` when the provenance file is a link
    (it is written atomically and never through a link).

    ``generator="author"`` records an illustration the human author made (no script and no ledger link
    required; given ones are still validated). ``extra``: further JSON fields (``tool``, ``spec``,
    ``script_sha256`` …; :class:`FigureProvenance` keeps unknown fields) — they never replace the
    fields above, so what :func:`check_figure` accepts or refuses is unchanged."""
    clash = sorted(set(extra or {}) & _CORE_FIELDS)
    if clash:
        raise ValueError(f"extra provenance fields may not replace {clash}")
    if generator == "author":
        problem = inputs.problem(ledger_entries, runs) if (ledger_entries or runs) else None
        if problem is not None:
            from orange_core.papers.errors import FigureInputsInvalid

            raise FigureInputsInvalid(
                f"figure {image.name}: its ledger inputs are not usable ({problem})",
                details={"figure": image.name, "reason": problem},
            )
        return _write_record(
            image,
            FigureProvenance(
                generator="author",
                script=script.strip() or None,
                ledger_entries=list(ledger_entries),
                runs=list(runs),
                sha256=_sha256(image),
                created_at=utcnow(),
                note=note,
                **dict(extra or {}),
            ),
        )
    if not script.strip():
        from orange_core.papers.errors import GeneratedFigureForbidden

        raise GeneratedFigureForbidden(
            "a figure needs the script that produced it", details={"figure": image.name}
        )
    problem = inputs.problem(ledger_entries, runs)
    if problem is not None:
        from orange_core.papers.errors import FigureInputsInvalid

        raise FigureInputsInvalid(
            f"figure {image.name}: its ledger inputs are not usable ({problem})",
            details={"figure": image.name, "reason": problem},
        )
    record = FigureProvenance(
        generator="code",
        script=script,
        ledger_entries=list(ledger_entries),
        runs=list(runs),
        sha256=_sha256(image),
        created_at=utcnow(),
        note=note,
        **dict(extra or {}),
    )
    return _write_record(image, record)


def _write_record(image: Path, record: FigureProvenance) -> Path:
    path = image.with_name(image.name + ".provenance.json")
    data = record.model_dump(mode="json", exclude_none=True)
    text = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)
    # atomically, never through a link (papers.file_link: a planted link is not overwritten)
    paper_files.write_text(image.parent, path, text + "\n")
    return path
