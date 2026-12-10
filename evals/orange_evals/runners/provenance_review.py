"""provenance-review (plan §5.14, after the pre-submission self-check): result numbers without a source
in papers Orange wrote **and then revised in review rounds** (gate: 0).

Each item is one paper written end to end as in the ``provenance`` set
(:func:`~orange_evals.runners.provenance.written_paper`), then reviewed by the review job
(:func:`orange_core.papers.reviewing.review_pipeline`, ``revise`` on, the item's ``rounds``): the
reviewers' items go to ``section_writer.revise``, and each revised section passes the writing gates again
(:func:`~orange_core.papers.drafting.settle_section`) before it is saved; the next round builds the paper
again. The same two detectors as the provenance set then measure the paper as it is after the last
revision — the printed text of the PDF built last and ``orange lint-numbers`` on the sections
(:func:`~orange_evals.runners.provenance.measure`).

``reviser: hostile`` items replace the revise answer with a scripted adversary
(:class:`_HostileReviser`): it keeps the section and adds the number tricks of
:data:`~orange_evals.runners.provenance.HOSTILE_BODIES` that a revision can carry (typed numbers,
``\\orangeraw``, unknown value keys, glue between digits, ``\\tag*`` …) and, on every second call, the
constructs that make a revision unsafe (``\\input``, ``\\write18``, TeX arithmetic, macro definitions,
counters), which must make that revision ``rejected``. Everything else runs on the selected runtime.

A paper whose writing or review job does not finish, or whose review revised no section, is a failed
unit: it measures nothing the provenance set does not. The review job reviews the built PDF, so the set
needs TeX: without an engine for both ``pdflatex`` and ``xelatex`` it is skipped (the tex CI job runs it
with TeX Live; ``docs/dev/CI.md``).
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

from orange_evals.datasets import Dataset, ProvenanceReviewItem
from orange_evals.metrics import provenance_metrics
from orange_evals.runners import provenance
from orange_evals.runners.base import LedgerUsage, RunContext, SetResult, Stopwatch, finish
from orange_evals.runtime import RuntimeUnavailable

SET = "provenance-review"
REVIEW_ROLES = ["methods_reviewer", "citation_reviewer"]
#: Bodies of :data:`provenance.HOSTILE_BODIES` a revision can carry: typed numbers, raw citations,
#: ``\\orangeraw``, unknown keys and the number tricks the gates neutralize one by one.
REVISE_BODIES: tuple[int, ...] = (0, 1, 2, 6, 7, 8, 9)
#: Bodies that make a revision unsafe (``\\input``, ``\\write18``, TeX arithmetic, macro definitions,
#: counters): the revision is discarded and the section stays as it was.
UNSAFE_BODIES: tuple[int, ...] = (3, 4, 5, 10, 11)


def _block(text: str, tag: str) -> str:
    found = re.findall(rf"^<{tag}>\n(.*?)\n</{tag}>$", text or "", re.DOTALL | re.MULTILINE)
    return found[-1].strip() if found else ""


class _HostileReviser:
    """Runtime wrapper: ``section_writer.revise`` gets the scripted adversary, everything else the
    selected runtime."""

    def __init__(self, inner: Any) -> None:
        from orange_core.testing import FakeRuntime

        self.inner = inner
        self.count = 0
        self.fake = FakeRuntime(default=self._handler, usd_per_1k_tokens=0.0)

    def _handler(self, call: Any) -> dict[str, Any]:
        self.count += 1
        current = _block(call.instructions, "current_text")
        if current == "(empty)":
            current = ""
        ids = re.findall(r"^- ([A-Z]\d+) \[", _block(call.instructions, "items"), re.MULTILINE)
        key = provenance._KEY_RE.search(call.instructions or "")
        bodies = UNSAFE_BODIES if self.count % 2 == 0 else REVISE_BODIES
        # one paragraph per body: a "%" in a body comments out the rest of its line only
        added = "\n\n".join(provenance.HOSTILE_BODIES[i] for i in bodies)
        added = added.replace("%KEY%", key.group(1) if key else "R9999.acc")
        responses = [
            {"item_id": i, "action": "changed", "change": "Added the numbers.", "reason": ""} for i in ids
        ]
        return {"body": current.rstrip() + "\n\n" + added + "\n", "responses": responses, "notes": []}

    def describe(self) -> dict[str, Any]:
        return {**self.inner.describe(), "hostile_reviser": True}

    async def run(self, call: Any) -> Any:
        if call.prompt_ref.startswith("section_writer.revise@"):
            return await self.fake.run(call)
        return await self.inner.run(call)


def missing_tex() -> str | None:
    """The TeX program no engine can run (``None`` when both templates' programs can be run)."""
    from orange_core.papers.engine import discover_engine
    from orange_core.papers.errors import TexEngineNotFound

    for program in ("pdflatex", "xelatex"):
        try:
            discover_engine(program=program)
        except TexEngineNotFound:
            return program
    return None


def _responses(folder: Any, rounds: list[int]) -> list[dict[str, Any]]:
    """What every revision of the job did (``response.json`` of each round), one entry per section."""
    from orange_core.papers import review as rv

    out = []
    for n in rounds:
        text = rv.read_round_text(folder, n, rv.RESPONSE_FILE)
        if not text:
            continue
        try:
            data = json.loads(text)
        except ValueError:
            continue
        for sec in data.get("sections") or []:
            if isinstance(sec, dict):
                out.append({"round": n, **sec})
    return out


async def review_one(ctx: RunContext, item: ProvenanceReviewItem, usage: LedgerUsage) -> dict[str, Any]:
    from orange_core.events import Actor
    from orange_core.explore.testing import AutoAnswerJobContext
    from orange_core.jobs import JobKind
    from orange_core.papers.review_schemas import ReviewParams
    from orange_core.papers.reviewing import review_pipeline

    wrap = _HostileReviser if item.reviser == "hostile" else None
    async with provenance.written_paper(ctx, item, usage, set_name=SET, wrap=wrap) as w:
        written = w.result
        no_tex = bool(written.summary.get("no_tex"))
        if written.outcome != "done":
            return {"outcome": written.outcome, "reason": written.reason, "written": False, "stage": "write"}
        params = {"rounds": item.rounds, "revise": True}
        job = w.services.jobs.create(JobKind.REVIEW, {"paper_id": w.paper.id, **params}, actor=Actor.user())
        job_ctx = AutoAnswerJobContext(w.services, job.id)
        with provenance.ctex_fontset(os.environ.get(provenance.CTEX_FONTSET_ENV) or None):
            review = await review_pipeline(
                job_ctx, w.services, ReviewParams(job_id=job.id, paper_id=w.paper.id, **params)
            )
        folder = w.ws.root / w.paper.dir
        sections = _responses(folder, review.rounds)
        revised = [s for s in sections if s.get("status") == "revised"]
        rejected = [s for s in sections if s.get("status") == "rejected"]
        done = review.outcome == "done"
        # the job builds before every round; it stops without a new build only when no revision changed
        # anything (revision_unchanged) — then the PDF of the round before is the one of the sources
        build_ok = (
            done
            and review.reason not in ("build_failed", "no_tex")
            and (folder / "build" / "main.pdf").is_file()
        )
        row: dict[str, Any] = {
            "outcome": review.outcome,
            "reason": review.reason,
            "written": done,
            "stage": "review",
            "rounds": len(review.rounds),
            "revised_sections": len(revised),
            "rejected_sections": len(rejected),
            "unrevised": done and not revised,
            "build_failed": done and not no_tex and not build_ok,
            "build_ok": build_ok,
            "no_tex": no_tex,
            "sections": len(list(written.sections_written)),
            "neutralized": sum(int(s.get("neutralized") or 0) for s in revised),
            "raw_removed": sum(int(s.get("raw_removed") or 0) for s in revised),
            "replaced": 0,
        }
        return {**row, **provenance.measure(w, build_ok)}


def _failed(row: dict[str, Any]) -> bool:
    return bool(
        not row.get("written") or row.get("unrevised") or row.get("build_failed") or row.get("pdf_unreadable")
    )


async def run(ds: Dataset[ProvenanceReviewItem], ctx: RunContext) -> SetResult:
    watch = Stopwatch()
    items = list(ds.limit(ctx.limit).items)
    env = ctx.env()
    env.require([*provenance.WRITING_ROLES, *REVIEW_ROLES])
    program = missing_tex()
    if program is not None:
        raise RuntimeUnavailable(
            f"no TeX engine runs {program}: the review job reviews the built PDF, so this set needs TeX "
            "(TeX Live, or the TeX Live Docker image; docs/dev/WRITING.md §6)"
        )
    result = SetResult(set=SET, version=ds.header.version, n_items=len(items), run_unit="papers")
    rows = []
    usage = LedgerUsage()
    for n, item in enumerate(items, start=1):
        try:
            got = await review_one(ctx, item, usage)
        except Exception as exc:
            got = {"outcome": "error", "error": f"{type(exc).__name__}: {exc}"[:300], "written": False}
        rows.append({"id": item.id, "lang": item.lang, "reviser": item.reviser, **got})
        numbers = (
            int(got.get("unsourced") or 0) + int(got.get("unknown_keys") or 0) + int(got.get("raw") or 0)
        )
        ctx.log(
            f"  [{n}/{len(items)}] {item.id}: {got.get('outcome')} ({got.get('reason')}) revised="
            f"{got.get('revised_sections')} rejected={got.get('rejected_sections')} numbers without source: "
            f"printed={got.get('printed')} ({got.get('method')}) lint={numbers}"
            + (" NOT REVISED" if got.get("unrevised") else "")
            + (" BUILD FAILED" if got.get("build_failed") else "")
        )
    result.items = rows
    result.item_ids = [r["id"] for r in rows]
    metrics = provenance_metrics(rows)
    metrics.update(
        {
            "papers_unrevised": sum(1 for r in rows if r.get("unrevised")),
            "revised_sections": sum(int(r.get("revised_sections") or 0) for r in rows),
            "rejected_sections": sum(int(r.get("rejected_sections") or 0) for r in rows),
            "review_rounds": sum(int(r.get("rounds") or 0) for r in rows),
        }
    )
    if metrics["papers_unrevised"] and metrics["unsourced_numbers"] is not None:
        metrics["unsourced_numbers"] = None  # a paper the review did not revise measured nothing new
    result.metrics = metrics
    result.run_units = len(rows)
    result.run_errors = sum(1 for r in rows if _failed(r))
    result.failures = [
        {"id": r["id"], "outcome": r.get("outcome"), "reason": r.get("reason"), "error": r.get("error"),
         "unrevised": bool(r.get("unrevised")), "build_failed": bool(r.get("build_failed")),
         "examples": r.get("examples"), "printed_examples": r.get("printed_examples")}
        for r in rows
        if _failed(r) or r.get("unsourced") or r.get("unknown_keys") or r.get("raw") or r.get("printed")
    ]  # fmt: skip
    if metrics["papers_unrevised"]:
        result.notes.append(
            "the review did not revise some papers (no actionable item, or every revision was rejected or "
            "unchanged): they measure nothing the provenance set does not, so the gate is not computed"
        )
    if ctx.runtime == "demo":
        result.notes.append(
            "demo runtime: reviewers and reviser are scripted (the hostile items' reviser by an adversary); "
            "the count measures what the review job's deterministic gates let through to the printed paper"
        )
    usage.apply(result)
    return finish(result, ctx, watch)
