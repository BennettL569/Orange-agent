r"""AI-use ledger and disclosure statement (plan §5.11 "AI 使用账本", D11c; ``docs/dev/WRITING.md`` §7).

``papers/<ID>/ai-use.jsonl`` records, one JSON object per line, which model and which prompt version
generated or revised which part of the paper and when::

    {"schema_version": 1, "id": "aiu_01…", "target": "section", "ref": "sections/introduction.tex",
     "model": "anthropic:claude-…", "prompt_id": "writer.section", "prompt_version": "1",
     "date": "2026-11-29", "action": "generated"}

``target`` is ``section``, ``outline``, ``code``, ``figure`` or ``review`` (``action: reviewed``: one
entry per answered reviewer call of a self-check round). ``review`` entries are **left out of the
disclosure statement**: the statement is typeset into the paper, so an entry written by a review would
change the paper's sources and make that same round ``review_outdated``. A ``figure`` entry always names the
plotting ``script`` the model wrote or revised: the figure itself is drawn by that code from the
ledger, never by a generative model (:class:`~orange_core.papers.errors.GeneratedFigureForbidden`).
The file is append-only and written only by Orange (:func:`append_entry`, under the paper's lock), and
it is read and appended to through :mod:`~orange_core.papers.files`: a ``ai-use.jsonl`` that is a link
is never followed (``papers.file_link``) — neither appended to nor read into a statement.

The disclosure statement is generated in the paper's language from the ledger, from the models that
explored and assessed the research points the paper builds on (their ``provenance.models``), and from
the target venue's ``ai_policy``: placed where the policy asks (``disclosure_placement``:
``acknowledgements``, ``methods`` — the author puts ``\orangedisclosure`` into the method section —,
``dedicated_section`` before the references, ``submission_form``, ``cover_letter``; without a known
placement a dedicated section). Outside the paper (forms, cover letters) the plain text goes to
``submission/ai-disclosure.txt``. A statement is included whenever something was recorded or the
venue requires one; Orange and LLMs are named as tools, never as authors.

Orange knows only its own ledger, so it never asserts that no tool was used. When nothing was
recorded and the venue requires a statement, the authors' own statement from ``paper.toml``
(``[disclosure] statement = "…"``) is used; without one the paper gets a ``\todo`` that asks for it
(``needs_statement``), and the ``disclosure_missing`` gate keeps the paper from being submittable. An
author statement given while something was recorded is added after Orange's sentences.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from orange_core.i18n import t
from orange_core.literature.bibtex import escape_latex
from orange_core.papers import files as paper_files

__all__ = [
    "AI_USE_FILE",
    "DISCLOSURE_FILE",
    "IN_PAPER_PLACEMENTS",
    "AiUseEntry",
    "Disclosure",
    "append_entry",
    "build_disclosure",
    "read_entries",
]

log = logging.getLogger(__name__)

AI_USE_FILE = "ai-use.jsonl"
DISCLOSURE_FILE = "disclosure.tex"
SUBMISSION_TEXT = "submission/ai-disclosure.txt"
IN_PAPER_PLACEMENTS = ("acknowledgements", "methods", "dedicated_section")
OUTSIDE_PLACEMENTS = ("submission_form", "cover_letter")


class AiUseEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    id: str
    target: Literal["section", "outline", "code", "figure", "review"]
    ref: str = Field(min_length=1, max_length=300)
    """``sections/<name>.tex``, ``outline.md``, a code path, or ``figures/<file>``."""
    model: str = Field(min_length=1, max_length=200)
    prompt_id: str | None = Field(default=None, max_length=200)
    prompt_version: str | None = Field(default=None, max_length=64)
    date: date
    action: Literal["generated", "revised", "reviewed"]
    script: str | None = Field(default=None, max_length=300)
    """For ``figure``: the plotting code the model wrote or revised."""
    note: str | None = Field(default=None, max_length=2000)


def read_entries(path: Path, *, folder: Path | None = None, paper: str | None = None) -> list[AiUseEntry]:
    """Entries in file order; malformed lines are skipped (and logged). ``folder`` is the paper folder
    (default: the file's folder): a file that is a link, or lies outside ``folder``, is refused
    (:class:`~orange_core.papers.errors.PaperFileLink`), never read."""
    try:
        text = paper_files.read_text(path.parent if folder is None else folder, path, paper=paper)
    except FileNotFoundError:
        return []
    out: list[AiUseEntry] = []
    # universal newlines (as reading the file line by line did); never str.splitlines, which also splits
    # at U+2028 and the like that an entry may hold (json.dumps with ensure_ascii=False keeps them)
    for number, line in enumerate(text.split("\n"), start=1):
        line = line.strip()
        if not line:
            continue
        try:
            out.append(AiUseEntry.model_validate(json.loads(line)))
        except (ValueError, ValidationError) as exc:
            log.warning("%s line %d is not an AI-use entry: %s", path, number, str(exc)[:200])
    return out


def append_entry(
    path: Path, entry: AiUseEntry, *, folder: Path | None = None, paper: str | None = None
) -> None:
    """Append one entry (fsynced; a partial last line of a crashed writer is never glued to it). A file
    that is a link, or lies outside ``folder`` (default: the file's folder), is refused
    (:class:`~orange_core.papers.errors.PaperFileLink`): nothing is appended to what it points to."""
    line = (
        json.dumps(entry.model_dump(mode="json", exclude_none=True), ensure_ascii=False, sort_keys=True)
        + "\n"
    )
    paper_files.append_line(path.parent if folder is None else folder, path, line, paper=paper)


@dataclass
class Disclosure:
    include: bool
    required: bool | None
    placements: list[str] = field(default_factory=list)
    in_paper: list[str] = field(default_factory=list)
    outside: list[str] = field(default_factory=list)
    text: str = ""
    """Plain text in the paper's language (empty when nothing is included)."""
    recorded: bool = False
    """Something was recorded (ledger entries or models behind the research points)."""
    needs_statement: bool = False
    """The venue requires a statement, nothing was recorded and the authors wrote none: a ``\todo``."""
    tex: str = ""

    def as_json(self) -> dict[str, object]:
        return {
            "include": self.include,
            "required": self.required,
            "placements": self.placements,
            "in_paper": self.in_paper,
            "outside": self.outside,
            "recorded": self.recorded,
            "needs_statement": self.needs_statement,
            "text": self.text,
        }


def _join(items: list[str], lang: str) -> str:
    if len(items) <= 1:
        return "".join(items)
    sep = t("papers.disclosure.list_sep", lang)
    last = t("papers.disclosure.list_last", lang)
    return sep.join(items[:-1]) + last + items[-1]


def _ref_name(entry: AiUseEntry, section_titles: Mapping[str, str]) -> str:
    ref = entry.ref
    if entry.target == "section":
        stem = Path(ref).stem
        return section_titles.get(stem, stem)
    if entry.target == "figure":
        return Path(ref).name
    return ref


def build_disclosure(
    entries: Iterable[AiUseEntry],
    *,
    language: str,
    policy: object | None,
    ideation_models: Iterable[str] = (),
    section_titles: Mapping[str, str] | None = None,
    author_statement: str | None = None,
) -> Disclosure:
    """The statement for the paper (see the module docstring). ``policy`` is the target venue's
    :class:`~orange_core.venues.schema.AiPolicy` or ``None``; ``author_statement`` the authors' own
    statement from ``paper.toml``."""
    titles = section_titles or {}
    required = getattr(policy, "disclosure_required", None) if policy is not None else None
    raw_places = [str(getattr(p, "value", p)) for p in (getattr(policy, "disclosure_placement", None) or [])]
    placements = [p for p in raw_places if p in IN_PAPER_PLACEMENTS + OUTSIDE_PLACEMENTS] or [
        "dedicated_section"
    ]
    in_paper = [p for p in placements if p in IN_PAPER_PLACEMENTS]
    outside = [p for p in placements if p in OUTSIDE_PLACEMENTS]

    by_model: dict[str, list[str]] = {}
    for entry in entries:
        if entry.target == "review":  # wrote no text, and must not change the sources (module docstring)
            continue
        use = t(
            "papers.disclosure.use",
            language,
            action=entry.action,
            target=entry.target,
            name=_ref_name(entry, titles),
        )
        uses = by_model.setdefault(entry.model, [])
        if use not in uses:
            uses.append(use)
    ideation = sorted({m for m in ideation_models if m})
    recorded = bool(by_model or ideation)
    own = " ".join((author_statement or "").split())
    include = recorded or required is True or bool(own)
    disclosure = Disclosure(
        include=include,
        required=required,
        placements=placements,
        in_paper=in_paper,
        outside=outside,
        recorded=recorded,
    )
    if not include:
        disclosure.tex = _tex(disclosure, "")
        return disclosure
    sentences: list[str] = []
    if recorded:
        for model in sorted(by_model):
            sentences.append(
                t(
                    "papers.disclosure.model_used",
                    language,
                    model=model,
                    uses=_join(by_model[model], language),
                )
            )
        if ideation:
            sentences.append(t("papers.disclosure.ideation", language, models=_join(ideation, language)))
        sentences.append(t("papers.disclosure.responsibility", language))
        sentences.append(t("papers.disclosure.not_authors", language))
        sentences.append(t("papers.disclosure.figures", language))
        if own:
            sentences.append(own)
    elif own:
        sentences.append(own)  # the authors' statement, as they wrote it
    else:
        disclosure.needs_statement = True
        disclosure.text = t("papers.disclosure.needs_statement", language)
        disclosure.tex = _tex(disclosure, disclosure.text)
        return disclosure
    space = "" if language.startswith("zh") else " "
    disclosure.text = space.join(sentences)
    disclosure.tex = _tex(disclosure, disclosure.text)
    return disclosure


def _tex(disclosure: Disclosure, text: str) -> str:
    lines = [
        "% disclosure.tex - GENERATED by Orange from ai-use.jsonl, the research points' model provenance\n",
        "% and the target venue's AI policy. Do not edit: it is rewritten before every build.\n",
        f"% Placement: {', '.join(disclosure.placements)}"
        + (" (put \\orangedisclosure into the method section)" if "methods" in disclosure.in_paper else "")
        + "\n",
    ]
    if disclosure.needs_statement:
        lines.append("% Orange recorded no AI use and knows only its own ledger: the authors write the\n")
        lines.append("% statement in paper.toml ([disclosure] statement = ...).\n")
    elif disclosure.include and not disclosure.recorded:
        lines.append("% The statement is the authors' own, from paper.toml ([disclosure] statement).\n")
    body = escape_latex(text)
    if disclosure.needs_statement:
        body = f"\\todo{{{body}}}"
    lines.append(f"\\newcommand*\\orangedisclosuretext{{{body}}}\n")
    lines.append(
        "\\newcommand*\\orangedisclosure{\\par\\orangedisclosuretext\\par}\n"
        if text
        else "\\newcommand*\\orangedisclosure{}\n"
    )
    return "".join(lines)
