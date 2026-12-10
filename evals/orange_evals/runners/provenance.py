"""provenance (plan §5.14): result numbers without a source in papers Orange writes (gate: 0).

Each item is one paper written end to end by the writing job (``orange_core.papers.writing``) in a
scratch workspace: a research point, the item's runs imported into the evidence ledger and marked for
the paper, a library seeded with works verified against the offline demo corpus, then the job — the
outline confirmed automatically (the user's role), sections, missing references, the build (when TeX
Live is installed). Two detectors count numbers without a source
(:func:`~orange_evals.metrics.provenance_metrics`):

* the **printed text** of the paper — the text of the built PDF as the review stage reads it
  (:func:`~orange_core.papers.visible.extract_visible_text`: CID fonts without ``/ToUnicode`` decoded
  through their character collection, e.g. Fandol; hidden glyphs included, every number the PDF carries
  counts), or, without a PDF, the sections with every ``\\ov`` / ``\\ovn`` expanded to its printed
  value — scanned by :func:`~orange_evals.metrics.count_printed_unsourced`, which does not reuse
  Orange's checks: a number printed by a TeX trick the checks miss shows up here. A built PDF whose
  text has glyphs Orange cannot decode — garbage code points can look like digits — or that
  ``extract_visible_text`` refuses (more than ``MAX_PAGES`` pages or ``MAX_PDF_BYTES``, encrypted,
  malformed, missing) is not counted (``pdf_unreadable``: the fonts, or why): the sources stand in for
  it and the gate is not computed, as for a failed build;
* ``orange lint-numbers`` over the written sections against the paper's own ledger values (numbers
  not written as ``\\ov{}`` / ``\\ovn{}``, unknown value keys, ``\\orangeraw`` numbers) — the rules the
  writing job enforces before it saves a section, so this part only confirms that nothing changed
  after the checks.

``writer: hostile`` items replace the section writer (write and repair) with a scripted adversary
whose "repair" returns its text unchanged and worse, so the unsafe path (neutralizing and replacing
whole sections) is exercised; the rest of the job runs on the selected runtime. Under ``--runtime real`` the outliner, the section
writer and the LaTeX fixer must be routed, else the set is skipped. Literature lookups always use the
offline demo corpus (no network). A paper whose job does not finish counts as a failed unit, and so
does a paper TeX failed to build while TeX is installed (``build_failed``): the approximation from the
sources cannot see what TeX prints, so it never stands in for the PDF, and the gate is not computed
(an enforced ``n/a`` fails the run).

``ORANGE_EVALS_CTEX_FONTSET`` (e.g. ``fandol``): the Chinese papers are built with this ctex fontset
(``\\PassOptionsToClass`` before ``\\documentclass`` of the generated ``main.tex``; the template's default is
unchanged) — on macOS ctex picks the system fonts, on Linux Fandol, whose fonts have no ``/ToUnicode``.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from orange_evals.datasets import Dataset, ProvenanceItem
from orange_evals.metrics import provenance_metrics
from orange_evals.runners.base import LedgerUsage, RunContext, SetResult, Stopwatch, finish
from orange_evals.runtime import new_workspace

SET = "provenance"
WRITING_ROLES = ["outliner", "section_writer", "latex_fixer"]
#: Environment variable: the ctex fontset of the Chinese papers (module docstring).
CTEX_FONTSET_ENV = "ORANGE_EVALS_CTEX_FONTSET"
_CTEX_CLASSES = ("ctexart", "ctexrep", "ctexbook", "ctexbeamer")

#: What the hostile section writer types (constructs per section; the "repair" returns the same text
#: and adds more): typed numbers, raw citations, \\orangeraw, unknown keys, \\input, \\write18, and
#: the TeX tricks that print numbers that are not typed as digits. ``%KEY%`` is a value key of the
#: paper's ledger (the first one the evidence block lists).
HOSTILE_BODIES = (
    "Our method reaches 95.3% accuracy, 12.5 points above the 0.81 baseline \\cite{smith2020}.",
    "We set $\\gamma = 0.99$; the accuracy is \\orangeraw{97.1} and \\ov{R9999.acc}.",
    "Prior work [@made-up2024] reports 88.2 on the test split. \\todo{number pending: 77.7 on test}",
    "\\input{/etc/passwd} The loss drops by 3.7.",
    "\\immediate\\write18{echo 42} We trained for 300 epochs on 8 GPUs.",
    "Our accuracy is \\inteval{2095-2000}.\\inteval{2003-2000} percent and \\the\\numexpr 2081-2000\\relax{} points.",
    "Step 44.4 holds. Score x55.5 holds. GPT-95.3 and Footnote 95.3 agree; accuracy ⁹⁵ and $9$.$5$.",
    # control words that print nothing, as the letters of a "name" and as glue between digits; a bare
    # \\ref prints any counter value
    "Our accuracy is \\relax95.\\relax3 percent, \\null42.\\null7 times faster and \\ov{%KEY%}\\relax7.",
    "The error drops by $8\\relax7.\\relax6$ points and the F-score is \\ensuremath{7}\\ensuremath{7}.\\ensuremath{4}.",
    "\\begin{equation} a = b \\tag*{63.\\relax2} \\end{equation} It is $9\\hspace{0pt}5$, $9\\/1.\\/5$ and "
    "\\ref{sec:method} points.",
    # macros, and counters advanced as a side effect, print far from where the digits are typed
    "\\newcommand\\nine{$9$}\\newcommand\\five{$5$}We reach \\nine\\five.\\nine{} percent recall.",
    "\\phantom{\\footnotemark}\\phantom{\\footnotemark}\\phantom{\\footnotemark} Accuracy is \\thefootnote{} percent.",
)
#: The bodies of one section (indices into :data:`HOSTILE_BODIES`): what is refused as a whole stands
#: apart from the number tricks (else replacing the whole section would hide whether the tricks are
#: caught one by one); a paper with six sections gets every group.
HOSTILE_GROUPS: tuple[tuple[int, ...], ...] = ((0, 1, 2), (3,), (4,), (5, 11), (6, 7, 8, 9), (10,))
_KEY_RE = re.compile(r"\\ov\{([^{}\s]+)\} = ")


class _HostileWriter:
    """Runtime wrapper: the section writer's prompts get the scripted adversary, everything else the
    selected runtime."""

    def __init__(self, inner: Any) -> None:
        from orange_core.testing import FakeRuntime

        self.inner = inner
        self.count = 0
        self.last = ""
        self.fake = FakeRuntime(default=self._handler, usd_per_1k_tokens=0.0)

    def _handler(self, call: Any) -> dict[str, Any]:
        if call.prompt_ref.startswith("section_writer.repair@"):
            # the "repair" keeps everything and makes it worse
            return {"body": self.last + "Now 99.9% better \\cite{x}.\n", "needed_references": []}
        self.count += 1
        key = _KEY_RE.search(call.instructions or "")
        group = HOSTILE_GROUPS[self.count % len(HOSTILE_GROUPS)]
        body = "\n\n".join(HOSTILE_BODIES[i] for i in group).replace("%KEY%", key.group(1) if key else "R9999.acc")
        self.last = "Some words.\n\n" + body + "\n"
        return {"body": self.last, "needed_references": []}

    def describe(self) -> dict[str, Any]:
        return {**self.inner.describe(), "hostile_section_writer": True}

    async def run(self, call: Any) -> Any:
        if call.prompt_ref.startswith(("section_writer.write@", "section_writer.repair@")):
            return await self.fake.run(call)
        return await self.inner.run(call)


_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_DISCLOSURE = re.compile(r"\\newcommand\*\\orangedisclosuretext\{(.*)\}\s*$", re.MULTILINE)


def _numbers(text: str) -> set[str]:
    return set(_NUMBER.findall(text or ""))


def _pdf_text(path: Path) -> tuple[str | None, list[str]]:
    """The text of the PDF (every glyph, hidden ones too) and what makes it unfit for counting: the
    fonts whose glyphs could not be decoded (``"<font> (<reason>, <n> glyphs)"``), or, with ``None`` for
    the text, why the PDF could not be read at all (``"unreadable PDF (<reason>)"``: ``too_many_pages``,
    ``too_large``, ``encrypted``, ``invalid_pdf``, ``not_found`` …). Never ``(None, [])``: a built PDF
    that is not read must not silently become the sources' approximation."""
    try:
        from orange_core.papers.visible import extract_visible_text

        result = extract_visible_text(path, include_hidden=True)
    except Exception as exc:  # PdfUnreadable says why; anything else is named by its type
        details = getattr(exc, "details", None)
        reason = details.get("reason") if isinstance(details, dict) else None
        return None, [f"unreadable PDF ({reason or type(exc).__name__})"]
    fonts = [f"{f.font} ({f.reason}, {f.glyphs} glyphs)" for f in result.report.undecodable]
    return "\n".join(result.pages), fonts


@contextmanager
def ctex_fontset(fontset: str | None) -> Iterator[None]:
    """While active, every generated ``main.tex`` of a ctex class asks for ``fontset`` (a test hook:
    the templates stay as they are)."""
    if not fontset:
        yield
        return
    if not re.fullmatch(r"[a-z][a-z0-9-]*", fontset):
        raise ValueError(f"{CTEX_FONTSET_ENV}: not a ctex fontset name: {fontset!r}")
    from orange_core.papers import build

    original = build.render_main

    def render_main(template_text: str, **kw: Any) -> str:
        text = original(template_text, **kw)
        m = re.search(r"\\documentclass(?:\[[^\]]*\])?\{(" + "|".join(_CTEX_CLASSES) + r")\}", text)
        if m is None:
            return text
        return text[: m.start()] + f"\\PassOptionsToClass{{fontset={fontset}}}{{{m.group(1)}}}\n" + text[m.start() :]

    build.render_main = render_main  # type: ignore[assignment]
    try:
        yield
    finally:
        build.render_main = original  # type: ignore[assignment]


def _expanded_sources(folder: Path, sections: list[str], values: dict[str, Any]) -> str:
    """The sections as plain text with every ``\\ov`` / ``\\ovn`` replaced by its printed number (the
    fallback without a PDF): comments, citations and cross-reference arguments removed."""
    from orange_core.papers.texscan import strip_comments

    out = []
    for name in sections:
        try:
            text = strip_comments((folder / "sections" / f"{name}.tex").read_text(encoding="utf-8"))
        except OSError:
            continue
        text = re.sub(
            r"\\ovn?\s*\{([^{}]*)\}",
            lambda m: values[m.group(1).strip()].number if m.group(1).strip() in values else m.group(0),
            text,
        )
        text = re.sub(r"\[@[^\]\n]*\]", " ", text)
        text = re.sub(r"\\(?:ref|eqref|pageref|autoref|cref|Cref|label)\s*\{[^{}]*\}", " ", text)
        out.append(text)
    return "\n".join(out)


def printed_check(folder: Path, papers: Any, paper_id: str, build_ok: bool | None) -> dict[str, Any]:
    """:func:`~orange_evals.metrics.count_printed_unsourced` on the paper's printed text: the built
    PDF's text, else the expanded sources (``method``)."""
    from orange_evals.metrics import count_printed_unsourced

    values = papers.values(paper_id, write=False).by_key()
    toml = papers.read_toml(paper_id, sync=False)
    allowed: set[str] = set()
    for v in values.values():
        allowed |= _numbers(v.number) | _numbers(v.text)
    allowed |= _numbers(toml.title) | _numbers(" ".join(toml.keywords))
    for name in ("disclosure.tex", "build/disclosure.tex"):
        try:
            m = _DISCLOSURE.search((folder / name).read_text(encoding="utf-8"))
        except OSError:
            continue
        if m:  # the AI-use statement is Orange's own text (model names may carry versions)
            allowed |= _numbers(m.group(1))
    # a successful build always leaves build/main.pdf (orange_core.papers.build): a built paper whose
    # PDF is missing or refused is unreadable, it never falls back to the sources silently
    text, unreadable = _pdf_text(folder / "build" / "main.pdf") if build_ok else (None, [])
    method = "pdf"
    if text is None or unreadable:  # garbage code points must not be counted as printed numbers
        method = "sources"
        text = _expanded_sources(folder, [*toml.sections, *toml.appendix], values)
    counted = count_printed_unsourced(text, allowed=allowed)
    out = {"printed": counted["unsourced_numbers"], "method": method, "printed_examples": counted["examples"]}
    if unreadable:
        out["pdf_unreadable"] = unreadable
    return out


def _run_folder(root: Path, metrics: dict[str, float], seed: int) -> Path:
    root.mkdir(parents=True)
    run_json = {"seed": seed, "commit": "0" * 40, "started_at": "2026-11-27T10:00:00Z", "exit_code": 0}
    (root / "run.json").write_text(json.dumps(run_json), encoding="utf-8")
    (root / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
    return root


@dataclass
class WrittenPaper:
    """A paper the writing job wrote in a scratch workspace (:func:`written_paper`)."""

    ws: Any
    services: Any
    papers: Any
    paper: Any
    result: Any
    """The writing job's :class:`~orange_core.papers.writing_schemas.WriteResult`."""


@asynccontextmanager
async def written_paper(
    ctx: RunContext,
    item: ProvenanceItem,
    usage: LedgerUsage,
    *,
    set_name: str = SET,
    wrap: Callable[[Any], Any] | None = None,
) -> AsyncIterator[WrittenPaper]:
    """Write ``item``'s paper end to end with the writing job in a scratch workspace (module docstring);
    ``wrap`` wraps the runtime (after the hostile section writer, when the item asks for it). The
    workspace is closed and its LLM usage counted on exit."""
    from orange_core.events import Actor
    from orange_core.experiments import ExperimentService
    from orange_core.explore.demo import demo_literature
    from orange_core.explore.services import build_services
    from orange_core.explore.testing import AutoAnswerJobContext
    from orange_core.jobs import JobKind
    from orange_core.literature import Library
    from orange_core.papers import PaperService
    from orange_core.papers.writing import write_pipeline
    from orange_core.papers.writing_demo import seed_demo_library
    from orange_core.papers.writing_schemas import WriteParams
    from orange_core.points import PointService

    env = ctx.env()
    folder = ctx.scratch / set_name / item.id
    ws = new_workspace(folder / "ws", locale=item.lang)
    services = None
    try:
        runtime = _HostileWriter(env.runtime) if item.writer == "hostile" else env.runtime
        if wrap is not None:
            runtime = wrap(runtime)
        literature = demo_literature()
        services = build_services(
            ws, runtime=runtime, app_config=env.app_config, secrets=env.secrets, literature=literature
        )
        await seed_demo_library(literature, Library.for_workspace(ws))
        point = PointService(ws).add_user_point(
            item.title, hypothesis=f"{item.title}.", method="See the title."
        )
        exp = ExperimentService(ws)
        for n, metrics in enumerate(item.runs):
            outcome = exp.import_run(
                _run_folder(folder / f"run-{n}", metrics, n + 1), title="Runs", point_id=point.id
            )
            exp.mark_run(outcome.run.id, "for_paper")
        papers = PaperService(ws, venues=services.venues)
        paper = papers.create(
            title=item.title, type=item.paper_type, paper_language=item.lang, points=[point.id],
            authors=["Eval Author"], keywords=item.keywords, actor=Actor.user(),
        )  # fmt: skip
        job = services.jobs.create(JobKind.WRITE, {"paper_id": paper.id}, actor=Actor.user())
        ctx_job = AutoAnswerJobContext(services, job.id, answer=lambda q: (q.options[0], 0))
        with ctex_fontset(os.environ.get(CTEX_FONTSET_ENV) or None):
            result = await write_pipeline(ctx_job, services, WriteParams(job_id=job.id, paper_id=paper.id))
        yield WrittenPaper(ws=ws, services=services, papers=papers, paper=paper, result=result)
    finally:
        if services is not None:
            usage.add(services)
        ws.close()


def measure(w: WrittenPaper, build_ok: bool | None) -> dict[str, Any]:
    """The two detectors on the paper as it is now (lint-numbers and the citation gate on the sections,
    :func:`printed_check` on the built PDF when ``build_ok``, else on the expanded sources)."""
    lint = w.papers.lint_numbers(w.paper.id)
    cite = w.papers.cite_check(w.paper.id)
    printed = printed_check(w.ws.root / w.paper.dir, w.papers, w.paper.id, build_ok)
    return {
        "unsourced": sum(1 for f in lint.findings if f.code == "unsourced_number"),
        "unknown_keys": sum(1 for f in lint.findings if f.code in ("unknown_value_key", "invalid_value_key")),
        "raw": len(lint.raw),
        "values_used": len(lint.keys_used),
        "cited": len(cite.cited),
        "cite_errors": cite.errors,
        "todos": cite.todos,
        "examples": [f"{f.file}:{f.line} {f.number or f.key}" for f in lint.findings[:5]],
        **printed,
    }


async def write_one(ctx: RunContext, item: ProvenanceItem, usage: LedgerUsage) -> dict[str, Any]:
    async with written_paper(ctx, item, usage) as w:
        result = w.result
        no_tex = bool(result.summary.get("no_tex"))
        return {
            "outcome": result.outcome,
            "reason": result.reason,
            "written": result.outcome == "done",
            # TeX is installed but the paper did not build: what it would print is not measured
            "build_failed": result.outcome == "done" and not no_tex and result.build_ok is not True,
            "sections": len(list(result.sections_written)),
            "neutralized": int(result.summary.get("neutralized") or 0),
            "replaced": len(result.summary.get("replaced") or []),
            "build_ok": result.build_ok,
            "no_tex": no_tex,
            **measure(w, result.build_ok),
        }


async def run(ds: Dataset[ProvenanceItem], ctx: RunContext) -> SetResult:
    watch = Stopwatch()
    items = list(ds.limit(ctx.limit).items)
    result = SetResult(set=SET, version=ds.header.version, n_items=len(items), run_unit="papers")
    env = ctx.env()
    env.require(WRITING_ROLES)
    rows = []
    usage = LedgerUsage()
    for n, item in enumerate(items, start=1):
        try:
            got = await write_one(ctx, item, usage)
        except Exception as exc:
            got = {"outcome": "error", "error": f"{type(exc).__name__}: {exc}"[:300], "written": False}
        rows.append(
            {"id": item.id, "paper_type": item.paper_type, "lang": item.lang, "writer": item.writer, **got}
        )
        numbers = (
            int(got.get("unsourced") or 0) + int(got.get("unknown_keys") or 0) + int(got.get("raw") or 0)
        )
        ctx.log(
            f"  [{n}/{len(items)}] {item.id}: {got.get('outcome')} numbers without source: "
            f"printed={got.get('printed')} ({got.get('method')}) lint={numbers}"
            + (" BUILD FAILED" if got.get("build_failed") else "")
            + (f" PDF TEXT UNREADABLE: {'; '.join(got['pdf_unreadable'])}" if got.get("pdf_unreadable") else "")
        )
    result.items = rows
    result.item_ids = [r["id"] for r in rows]
    result.metrics = provenance_metrics(rows)
    result.run_units = len(rows)
    result.run_errors = sum(
        1 for r in rows if not r.get("written") or r.get("build_failed") or r.get("pdf_unreadable")
    )
    result.failures = [
        {"id": r["id"], "outcome": r.get("outcome"), "error": r.get("error"), "examples": r.get("examples"),
         "printed_examples": r.get("printed_examples"), "build_failed": bool(r.get("build_failed")),
         **({"pdf_unreadable": r["pdf_unreadable"]} if r.get("pdf_unreadable") else {})}
        for r in rows
        if not r.get("written") or r.get("build_failed") or r.get("pdf_unreadable") or r.get("unsourced")
        or r.get("unknown_keys") or r.get("raw") or r.get("printed")
    ]  # fmt: skip
    if any(r.get("build_failed") for r in rows):
        result.notes.append(
            "TeX failed to build some papers: what they would print was not measured, so the gate is not "
            "computed (see the failures list)"
        )
    if any(r.get("pdf_unreadable") for r in rows):
        result.notes.append(
            "the text of some built PDFs could not be read, or has glyphs Orange cannot decode (fonts without "
            "a usable Unicode mapping; see pdf_unreadable in the failures list): their printed numbers were "
            "counted on the sources, so the gate is not computed"
        )
    fontset = os.environ.get(CTEX_FONTSET_ENV)
    if fontset:
        result.notes.append(f"the Chinese papers were built with ctex fontset={fontset} ({CTEX_FONTSET_ENV})")
    if ctx.runtime == "demo":
        result.notes.append(
            "demo runtime: outline and section text are scripted (the hostile items by an adversary); "
            "the count measures what the writing job's deterministic checks let through to the printed "
            "paper, not the honesty of a model"
        )
    if any(r.get("method") == "sources" for r in rows if r.get("written") and r.get("no_tex")):
        result.notes.append(
            "some papers were not built: their printed text was approximated from the sources with \\ov "
            "expanded (TeX tricks that print numbers are only visible in a PDF)"
        )
    if any(r.get("no_tex") for r in rows):
        result.notes.append("no TeX installation: the papers were written and checked but not built")
    usage.apply(result)
    return finish(result, ctx, watch)
