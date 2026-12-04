r"""``orange-values.tex``: the ledger numbers a paper may print (plan §5.10; ``docs/dev/WRITING.md`` §3).

Which ledger entries become macros:

* entries of runs **linked** to the paper — runs of its research points (``paper.toml`` ``points``),
  of its experiments (``experiments``) and runs it lists (``runs``);
* of those, runs marked ``for_paper``; a run without a mark only when ``paper.toml`` lists it in
  ``runs`` (the author chose it explicitly); a **void run never**, even when listed;
* entries of runs whose import never committed are ignored (``ExperimentService.ledger``).

Keys are stable and TeX-safe (``[A-Za-z0-9.-]``): ``<run>.<metric>[.<split>][.s<seed>]``, e.g.
``R0003.bleu.test.s7``. The metric and split are slugged (lower case, ``a-z0-9`` runs joined by
``-``; a name without such characters, e.g. Chinese, becomes ``m`` + 8 hex digits of its SHA-256).
Entries of one run that slug to the same key get ``-2``, ``-3`` … in ledger order; the ledger is
append-only, so a key never moves to another entry.

Formatting is stored with the key (``paper.toml`` ``[values."<key>"]``: ``precision``, ``unit``,
``scale``). Defaults: integers as integers, other values rounded half-even to at most 4 decimals with
trailing zeros dropped, values below 0.001 in scientific notation with 3 significant digits; the
unit is the ledger's (``%`` printed without a space, others after a thin space).

The file defines ``\ov{key}`` (number and unit), ``\ovn{key}`` (number only) — both stop the build
with a ``Package orange-values Error`` on an unknown key — and ``\orangeraw{…}`` for numbers the
author asserts by hand (printed as written; ``lint-numbers`` lists them). ``values.json`` holds the
same data for tools. Both files are a pure function of the ledger, the runs' marks and
``paper.toml``: regenerating without a change writes nothing.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any

from orange_core.experiments.model import LedgerEntry, RunMark, RunSummary
from orange_core.literature.bibtex import escape_latex
from orange_core.papers.model import PaperToml, ValueFormat

__all__ = [
    "VALUES_FILE",
    "VALUES_JSON",
    "PaperValue",
    "ValuesResult",
    "collect_values",
    "entry_key_base",
    "format_number",
    "ledger_keys",
    "render_values_json",
    "render_values_tex",
    "select_runs",
    "slug_part",
]

VALUES_FILE = "orange-values.tex"
VALUES_JSON = "values.json"
_DEFAULT_DECIMALS = 4


@dataclass(frozen=True)
class PaperValue:
    key: str
    value: float
    """The ledger value (before ``scale``)."""
    number: str
    """Printed number (TeX)."""
    unit: str
    """Printed unit (TeX; empty for none)."""
    text: str
    """Plain-text rendering (``0.81``, ``31.5 BLEU``) for lists and suggestions."""
    run_id: str
    experiment_id: str
    point_id: str | None
    entry_id: str
    name: str
    split: str | None
    seed: int | None
    step: int | None
    ledger_unit: str | None
    source_file: str
    source_line: int | None

    def as_json(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "value": self.value,
            "number": self.number,
            "unit": self.unit,
            "text": self.text,
            "run": self.run_id,
            "experiment": self.experiment_id,
            "point": self.point_id,
            "entry": self.entry_id,
            "name": self.name,
            "split": self.split,
            "seed": self.seed,
            "step": self.step,
            "ledger_unit": self.ledger_unit,
            "source": {"file": self.source_file, "line": self.source_line},
        }


@dataclass
class ValuesResult:
    values: list[PaperValue] = field(default_factory=list)
    runs: list[str] = field(default_factory=list)
    """Runs whose entries are included."""
    excluded: list[dict[str, str]] = field(default_factory=list)
    """``{run, reason}``: ``void``, ``not_marked`` (linked but neither for_paper nor listed),
    ``not_found`` (listed in paper.toml but no such run)."""
    unused_formats: list[str] = field(default_factory=list)
    """``[values.<key>]`` entries of paper.toml that name no key."""

    def by_key(self) -> dict[str, PaperValue]:
        return {v.key: v for v in self.values}


def slug_part(text: str) -> str:
    """``val/acc@1`` → ``val-acc-1``; text without ``a-z0-9`` → ``m`` + 8 hex digits."""
    parts = re.findall(r"[a-z0-9]+", text.casefold().encode("ascii", "ignore").decode("ascii"))
    slug = "-".join(parts)[:60].strip("-")
    if slug:
        return slug
    return "m" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]


def select_runs(toml: PaperToml, runs: list[RunSummary]) -> tuple[list[RunSummary], list[dict[str, str]]]:
    """Runs whose ledger entries the paper may print, and the excluded ones with the reason."""
    points = set(toml.points)
    experiments = set(toml.experiments)
    listed = set(toml.runs)
    known = {r.id for r in runs}
    chosen: list[RunSummary] = []
    excluded: list[dict[str, str]] = []
    for run in sorted(runs, key=lambda r: r.id):
        linked = (
            run.id in listed
            or run.experiment_id in experiments
            or (run.point_id in points if run.point_id else False)
        )
        if not linked:
            continue
        if run.mark is RunMark.VOID:
            excluded.append({"run": run.id, "reason": "void"})
        elif run.mark is RunMark.FOR_PAPER or run.id in listed:
            chosen.append(run)
        else:
            excluded.append({"run": run.id, "reason": "not_marked"})
    for rid in sorted(listed - known):
        excluded.append({"run": rid, "reason": "not_found"})
    return chosen, excluded


def _plain_decimal(value: float, decimals: int, *, strip: bool) -> str:
    quantum = Decimal(1).scaleb(-decimals)
    text = format(Decimal(repr(value)).quantize(quantum, rounding=ROUND_HALF_EVEN), "f")
    if strip and "." in text:
        text = text.rstrip("0").rstrip(".")
    if text in ("-0", "-0." + "0" * decimals):
        text = text[1:]
    return text


def format_number(value: float, precision: int | None = None) -> tuple[str, str]:
    """``(tex, plain)`` of a value (see the module docstring for the default rule)."""
    if math.isnan(value) or math.isinf(value):
        raise ValueError("ledger values are finite")
    if precision is not None:
        plain = _plain_decimal(value, precision, strip=False)
    elif value == int(value) and abs(value) < 1e15:
        plain = str(int(value))
    elif abs(value) >= 1e-3:
        plain = _plain_decimal(value, _DEFAULT_DECIMALS, strip=True)
    else:
        mantissa, exponent = f"{value:.2e}".split("e")
        exp = int(exponent)
        sign = "-" if mantissa.startswith("-") else ""
        mant = mantissa.lstrip("-")
        tex = f"\\ensuremath{{{sign}{mant}\\times 10^{{{exp}}}}}"
        return tex, f"{sign}{mant}e{exp}"
    if plain.startswith("-"):
        return "\\ensuremath{-}" + plain[1:], plain
    return plain, plain


def _unit_tex(unit: str | None) -> tuple[str, str]:
    if not unit:
        return "", ""
    if unit == "%":
        return "\\%", "%"
    return "\\," + escape_latex(unit), " " + unit


def entry_key_base(entry: LedgerEntry) -> str:
    """``<run>.<metric>[.<split>][.s<seed>]`` of a ledger entry, before the ``-2`` suffix rule."""
    base = f"{entry.run_id}.{slug_part(entry.name)}"
    if entry.split:
        base += f".{slug_part(entry.split)}"
    if entry.seed is not None:
        base += f".s{entry.seed}" if entry.seed >= 0 else f".sm{-entry.seed}"
    return base


def ledger_keys(ledger: list[LedgerEntry]) -> dict[str, str]:
    """Entry id → value key, exactly as :func:`collect_values` names the entries of a paper's runs (keys
    start with the run id, so the ``-2``, ``-3`` … suffixes, given in ledger order, depend only on the
    entries of the same run)."""
    taken: set[str] = set()
    out: dict[str, str] = {}
    for entry in ledger:
        base = entry_key_base(entry)
        key = base
        n = 2
        while key in taken:
            key = f"{base}-{n}"
            n += 1
        taken.add(key)
        out[entry.id] = key
    return out


def collect_values(toml: PaperToml, runs: list[RunSummary], ledger: list[LedgerEntry]) -> ValuesResult:
    """The paper's values from the projected runs and the (committed) ledger entries."""
    chosen, excluded = select_runs(toml, runs)
    chosen_ids = {r.id for r in chosen}
    result = ValuesResult(runs=sorted(chosen_ids), excluded=excluded)
    taken: set[str] = set()
    for entry in ledger:  # file order: stable suffixes
        if entry.run_id not in chosen_ids:
            continue
        base = entry_key_base(entry)
        key = base
        n = 2
        while key in taken:
            key = f"{base}-{n}"
            n += 1
        taken.add(key)
        fmt = toml.values.get(key) or ValueFormat()
        scaled = entry.value * (fmt.scale or 1.0)
        number, plain = format_number(scaled, fmt.precision)
        unit = fmt.unit if fmt.unit is not None else entry.unit
        unit_tex, unit_plain = _unit_tex(unit)
        result.values.append(
            PaperValue(
                key=key,
                value=entry.value,
                number=number,
                unit=unit_tex,
                text=plain + unit_plain,
                run_id=entry.run_id,
                experiment_id=entry.experiment_id,
                point_id=entry.point_id,
                entry_id=entry.id,
                name=entry.name,
                split=entry.split,
                seed=entry.seed,
                step=entry.step,
                ledger_unit=entry.unit,
                source_file=entry.source.file,
                source_line=entry.source.line,
            )
        )
    result.values.sort(key=lambda v: v.key)
    result.unused_formats = sorted(set(toml.values) - taken)
    return result


def _comment_safe(text: str) -> str:
    return re.sub(r"[\r\n]+", " ", text)


VALUES_HEADER = (
    "% orange-values.tex - GENERATED by Orange from results/ledger.jsonl for paper {pid}.\n"
    "% Do not edit: it is rewritten by `orange paper values {pid}` and before every build.\n"
    "% Included: ledger entries of runs linked to the paper (its points, experiments and listed runs)\n"
    "% that are marked for_paper, plus unmarked runs listed in paper.toml `runs`. Void runs never.\n"
    "% Use \\ov{{key}} (number and unit) or \\ovn{{key}} (number only); an unknown key stops the build.\n"
    '% Formatting per key: paper.toml [values."<key>"] precision / unit / scale.\n'
)

_MACROS = r"""\makeatletter
% \newcommand first: a class or package that already defines one of these names stops the build
\newcommand*\ov{}\newcommand*\ovn{}\newcommand*\orangeraw{}
\newcommand*\orange@unknownvalue[1]{%
  \PackageError{orange-values}{Unknown value key `#1'}{The key is not in orange-values.tex.
    Run `orange paper values' to see the keys of this paper.}%
  \textbf{??}}
\newcommand*\orange@defvalue[3]{%
  \expandafter\def\csname orangev@n@#1\endcsname{#2}%
  \expandafter\def\csname orangev@u@#1\endcsname{#3}}
\DeclareRobustCommand*\ov[1]{\@ifundefined{orangev@n@#1}{\orange@unknownvalue{#1}}%
  {\@nameuse{orangev@n@#1}\@nameuse{orangev@u@#1}}}
\DeclareRobustCommand*\ovn[1]{\@ifundefined{orangev@n@#1}{\orange@unknownvalue{#1}}%
  {\@nameuse{orangev@n@#1}}}
\DeclareRobustCommand*\orangeraw[1]{#1}
"""


def render_values_tex(paper_id: str, result: ValuesResult) -> str:
    """The full ``orange-values.tex`` (deterministic: no time stamps, keys sorted)."""
    lines = [VALUES_HEADER.format(pid=paper_id), _MACROS]
    for v in result.values:
        where = f"{v.run_id} {v.name}"
        if v.split:
            where += f" split={v.split}"
        if v.seed is not None:
            where += f" seed={v.seed}"
        if v.step is not None:
            where += f" step={v.step}"
        lines.append(
            f"% {_comment_safe(where)} = {v.value!r} ({v.entry_id}, {_comment_safe(v.source_file)})\n"
        )
        lines.append(f"\\orange@defvalue{{{v.key}}}{{{v.number}}}{{{v.unit}}}\n")
    lines.append("\\makeatother\n")
    return "".join(lines)


def render_values_json(paper_id: str, result: ValuesResult) -> str:
    data = {
        "generated_by": "orange",
        "note": "GENERATED from results/ledger.jsonl; do not edit (see orange-values.tex)",
        "paper": paper_id,
        "runs": result.runs,
        "excluded": result.excluded,
        "values": [v.as_json() for v in result.values],
    }
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
