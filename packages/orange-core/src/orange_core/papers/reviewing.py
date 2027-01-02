"""The review job (``JobKind.REVIEW``; plan §5.12, D11b; ``docs/dev/WRITING.md`` part 3).

:func:`review_pipeline` is a durable pipeline like the writing job (:mod:`orange_core.papers.writing`,
ARCHITECTURE.md §6): **flow and every check are deterministic code, only judgments are LLM calls**;
one ``AgentCall`` is one ``ctx.step``; every event write carries ``<job>:a<attempt>:<step>[:<item>]``;
the report and the final ``job.progress`` come before the state change; pause / cancel at the
checkpoints; a budget that runs out pauses the job.

One round (at most ``rounds``: the job parameter, default ``paper.toml`` ``[review] max_rounds`` = 2):

1. **build** — the paper is built when its last successful build is not of the current sources (the
   safe build with the compile-fix loop of the writing job; without revisions no fixer runs);
2. **visible text** — the text of the built PDF with hidden text stripped
   (:func:`~orange_core.papers.visible.extract_visible_text`); the reviewers see nothing else of the PDF;
3. **inputs** — for the methods reviewer the ledger entries and run provenance behind every ``\\ov`` key
   the paper prints, the hand-typed ``\\orangeraw`` numbers, the outline's claims and the rigor
   checklist (:class:`~orange_core.shared_types.RigorItem`); for the citation reviewer every cited
   work's metadata, verification, abstract, citing sentences and any fresh citation-support verdicts
   (part 5);
4. **review** — ``paper.review_started`` (paper → ``reviewing``), one call per reviewer (strict JSON),
   then :func:`~orange_core.papers.review.settle_items` (evidence and quotes checked; unsupported items
   lowered or dropped) and :func:`~orange_core.papers.review.check_items` (Orange's own findings); the
   files go to ``papers/<ID>/reviews/round-<N>/`` and ``paper.reviewed`` records the counts and the
   open blockers (paper → ``revising``);
5. **revise** — when a blocker or major item is left, rounds are left and revisions are allowed (the
   job's ``revise`` and the venue's ``ai_policy.ai_text_allowed``): one ``section_writer.revise`` call
   per section with items, through the writing gates (:func:`~orange_core.papers.drafting.settle_section`),
   every item mapped to its change (``response.json`` / ``response.md``), an AI-use entry ``revised``;
   then lint-numbers and the citation gate run again and the next round builds again.

With the **review panel** (``paper.toml`` ``[review] panel`` or the job's ``panel``; off by default) the
methods call of step 4 is one call per model of the panel role ``review_panel``, each with the same
prompt and inputs; their items are settled one reviewer at a time and the role ``area_chair`` groups
them (:mod:`orange_core.papers.review_panel`: code builds the merged items from the reviewers' texts).

A round in which a reviewer's call failed is no complete self-check: Orange adds a ``reviewer_failed``
blocker (it keeps the paper from being submittable until a complete round, or the user accepts it) and
the job stops with ``reviewer_failed``. The reviewers never get the authors' names, e-mail addresses,
ORCIDs or affiliations: the visible text comes from a copy of the PDF that is built without them
(:meth:`~orange_core.papers.service.PaperService.anonymous_pdf`), and a line of the paper's own text that carries
one of them is replaced by :data:`~orange_core.papers.review.AUTHOR_BLOCK` before anything goes to a model.

A stopped job (pause, cancel, budget, failure) closes an open round as ``aborted``; a resumed job
continues after the rounds it finished (counted from the events) and does not revise again the sections
an interrupted revision already revised (``response.partial.json``). The reviewers never edit the paper.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from orange_core.errors import BudgetExceeded, ConflictError, OrangeError
from orange_core.events import Actor, NewEvent
from orange_core.explore import events as xev
from orange_core.explore.pipelines import LlmSpec, _cancel_job, _gather, _llm_step, _write_progress
from orange_core.explore.services import ExploreServices
from orange_core.i18n import t
from orange_core.jobs import JobCancelled, JobContext, JobPaused, JobState
from orange_core.literature.library import Library
from orange_core.papers import anonymity
from orange_core.papers import files as paper_files
from orange_core.papers import review as rv
from orange_core.papers import review_panel as rp
from orange_core.papers.drafting import (
    check_section,
    clean_model_text,
    definition_spans,
    raw_spans,
    section_body,
    settle_section,
)
from orange_core.papers.errors import PaperFileLink
from orange_core.papers.review_schemas import (
    AreaChairDraft,
    CitationReviewDraft,
    MethodsReviewDraft,
    ReviewItem,
    ReviewParams,
    ReviewResult,
    ReviewRound,
    SectionRevision,
)
from orange_core.papers.scaffold import section_file, section_title
from orange_core.papers.visible import blocking_pieces
from orange_core.papers.writing import (
    _Acc,
    _available_figures,
    _build_phase,
    _compose,
    _evidence_block,
    _figures_block,
    _papers,
    _prompt_version,
    _raw_removed,
    _references_block,
    _section_context,
    _sha,
    _todos,
    _w_build,
    _w_checks,
    _w_evidence,
    _write_report,
    _WriteRun,
    fence,
)
from orange_core.runtime_api import ModelRef
from orange_core.shared_types import RigorItem

__all__ = [
    "REVIEW_ACTIVITY_KEYS",
    "REVIEW_PHASES",
    "REVIEW_ROLES",
    "check_review_panel",
    "report_stopped_review_job",
    "review_pipeline",
    "reviewer_vars",
]

log = logging.getLogger(__name__)

REVIEW_ROLES: tuple[str, ...] = ("methods_reviewer", "citation_reviewer")
#: The reviewers configured as single roles when the review panel is on (its members are a panel role).
_PANEL_ROUND_ROLES: tuple[str, ...] = ("citation_reviewer", "area_chair")
_REVISE_ROLES: tuple[str, ...] = ("section_writer", "latex_fixer")
#: Characters of visible text a reviewer gets (a longer paper is cut, the report says so).
TEXT_LIMIT = 300_000
#: Excerpts the area chair gets: lines before and after a referenced line, lines per item, characters.
EXCERPT_CONTEXT = 4
EXCERPT_LINES = 40
EXCERPT_LIMIT = 60_000
#: Characters of a section body a revision call is shown; a longer section is not revised (``too_long``):
#: the reviser returns the whole body, so a cut would lose the rest of the section.
REVISE_LIMIT = 20_000
#: Stable ``job.progress`` phases of the review job (message ``explore.phase.<phase>``).
REVIEW_PHASES: tuple[str, ...] = (
    "starting", "building", "fixing", "extracting", "reviewing", "revising", "checking", "reporting",
    "paused", "done",
)  # fmt: skip
#: ``agents[].activity_key`` values of the review job (message ``explore.activity.<key>``).
REVIEW_ACTIVITY_KEYS: tuple[str, ...] = (
    "review_starting", "building", "fixing", "extracting_text", "reviewing_methods", "reviewing_citations",
    "reviewing_panel", "merging_reviews", "revising_section", "checking", "review_reporting",
)  # fmt: skip


# ============================================================================================
# step functions (run inside ctx.step)
# ============================================================================================


def _family_rule(
    s: ExploreServices, paper_id: str, roles: Sequence[str] = REVIEW_ROLES, panel: Sequence[ModelRef] = ()
) -> dict[str, list[str]]:
    """The families each reviewer role must not be served by: those of the configured ``writer`` and
    ``section_writer`` and those of every model the AI-use ledger records for the paper's sections (the
    models that wrote the text under review). Refused before anything is reviewed:
    :class:`~orange_core.models.errors.FamilyConflict` when a reviewer's model shares one (also: the very
    same model, whatever its family), :class:`~orange_core.models.errors.FamilyUnknown` when a family
    that must be compared is unknown (declaring it in ``~/.orange/models.toml`` allows the model).
    ``panel``: the members of the review panel, each held to the rule like a role; their result is
    keyed ``review_panel``."""
    from orange_core.models.errors import FamilyConflict, FamilyUnknown
    from orange_core.models.routing import check_constraints, same_model

    written: list[tuple[str | None, ModelRef, str]] = []  # (family, model, role) of the sections' text
    for entry in _papers(s).ai_use(paper_id):
        if entry.target != "section":
            continue
        try:
            ref = ModelRef.parse(entry.model)
        except (ValueError, OrangeError):
            continue  # "unknown" or a name typed by hand: nothing to compare
        role = (entry.prompt_id or "").split(".", 1)[0] or "writer"
        written.append((s.family_of(ref), ref, role))
    avoid: set[str] = {f for f, _r, _role in written if f}
    for other in ("writer", "section_writer"):
        try:
            plan = s.route(other)
        except OrangeError:
            continue
        if plan.primary is not None and s.family_of(plan.primary):
            avoid.add(str(s.family_of(plan.primary)))
    out: dict[str, list[str]] = {}
    routes = [(role, s.route(role)) for role in roles]
    routes += [("review_panel", s.route("review_panel", model_override=ref)) for ref in panel]
    for role, plan in routes:
        # raises FamilyConflict for a writer of the same family, or the same model
        issues = check_constraints(
            plan, app=s.app_config, project=s.workspace.config, catalog=s.catalog, others=s.task_plans()
        )
        assert plan.primary is not None
        unknown = next((i for i in issues if i.code == "models.constraint.family_unknown"), None)
        if unknown is not None:
            missing = unknown.ref if s.family_of(plan.primary) is None else unknown.other_ref
            raise FamilyUnknown(
                f"the model family of {missing} is unknown: {role} cannot be checked against {unknown.other_role}",
                details={"role": role, "model": plan.primary.ref, "other_role": unknown.other_role,
                         "other_model": unknown.other_ref, "unknown": missing},
            )  # fmt: skip
        mine = s.family_of(plan.primary)
        for family, ref, other_role in written:
            if same_model(plan.primary, ref) or (mine is not None and family == mine):
                raise FamilyConflict(
                    f"{role} ({plan.primary.ref}) is of the family of {ref.ref}, which wrote the paper's text",
                    details={"role": role, "other_role": other_role, "family": mine or family or ref.ref,
                             "model": plan.primary.ref, "other_model": ref.ref, "source": "ai_use"},
                )  # fmt: skip
            if mine is None:
                raise FamilyUnknown(
                    f"the model family of {plan.primary.ref} is unknown: {role} cannot be checked against {ref.ref}",
                    details={"role": role, "model": plan.primary.ref, "other_role": other_role,
                             "other_model": ref.ref, "unknown": plan.primary.ref},
                )  # fmt: skip
        out[role] = sorted(avoid)
    return out


def check_review_panel(s: ExploreServices, paper_id: str, panel: bool | None) -> list[ModelRef]:
    """The members of the review panel for a job of this paper, ``[]`` when the panel is off (``panel``
    ``None``: ``paper.toml`` ``[review] panel``). On, everything it needs is checked, so an incomplete
    configuration is refused before a job exists: the panel (size, families, prices), the
    ``area_chair`` and the family rule for every member, the area chair and the citation reviewer."""
    if panel is None:
        panel = _papers(s).read_toml(paper_id, sync=False).review.panel
    if not panel:
        return []
    members = s.panel("review_panel")
    s.require_priced_role("area_chair")
    _family_rule(s, paper_id, roles=_PANEL_ROUND_ROLES, panel=members)
    return members


def _r_settings(s: ExploreServices, params: ReviewParams, job_id: str) -> dict[str, Any]:
    papers = _papers(s)
    paper = papers.get(params.paper_id)
    papers.read_toml(paper.id, actor=Actor.system("review"))  # records a hand edit of paper.toml
    toml = papers.check_reviewable(paper.id)
    policy, _ = papers.venue_policy(toml)
    revise_blocked = "off" if not params.revise else papers.writing_policy_block(paper.id, toml=toml)
    members = check_review_panel(s, paper.id, params.panel)  # may have changed since the job was created
    reviewers = _PANEL_ROUND_ROLES if members else REVIEW_ROLES
    roles = list(reviewers) + (list(_REVISE_ROLES) if revise_blocked is None else [])
    for role in roles:  # a routing problem fails the job before anything is reviewed
        s.require_priced_role(role)
    # a reviewer of the writer's family would share its blind spots: checked against the configured
    # writers and the models that wrote the text; the calls are held to it too (fallbacks, served model)
    family_rule = _family_rule(s, paper.id, roles=reviewers, panel=members)
    if params.budget is not None:
        status = s.budget.status("job", job_id)
        if status.limit_source != "set":
            s.budget.set_limit(
                "job", job_id, float(params.budget), s.workspace.config.budget.currency,
                actor=Actor.user(), idem=f"{job_id}:budget",
            )  # fmt: skip
    lang = toml.paper_language
    sections = [(name, section_title(name, lang)) for name in [*toml.sections, *toml.appendix]]
    template = papers._template(toml).spec  # check_reviewable made sure that it can be used
    placement = list(getattr(policy, "disclosure_placement", []) or []) if policy else []
    return {
        "paper_id": paper.id,
        "dir": paper.dir,
        "title": toml.title,
        "type": toml.type.value,
        "language": lang,
        "locale": s.workspace.config.locale.agent_language,
        "venue": toml.venue,
        "keywords": list(toml.keywords),
        "points": list(toml.points),
        "sections": [list(x) for x in sections],
        "targets": [n for n, _ in sections],
        "environments": list(template.environments),
        "template_files": ["main.tex", *template.files],
        "figures": _available_figures(papers, paper),
        "disclosure_in_methods": "methods" in [str(getattr(p, "value", p)) for p in placement],
        "done": [],
        "demo": bool(getattr(s, "demo", False)),
        "engine": params.engine,
        "timeout_s": params.timeout_s,
        "rounds": int(params.rounds or toml.review.max_rounds),
        "revise_blocked": revise_blocked,
        "family_rule": family_rule,
        "panel": [m.ref for m in members],  # [] = the review panel is off
    }


def _r_job_rounds(s: ExploreServices, st: dict[str, Any], job_id: str) -> dict[str, Any]:
    """The rounds this job finished in earlier attempts (from the events) and whether the last one
    was already followed by a revision (its ``response.json`` exists): a resumed job continues there."""
    from orange_core.papers import events as pevents

    rounds: list[dict[str, Any]] = []
    accepted: dict[int, set[str]] = {}
    for event in s.workspace.events.effective_events():
        if event.subject == st["paper_id"] and event.type == pevents.PAPER_REVIEW_ACCEPTED:
            accepted.setdefault(event.data["round"], set()).update(event.data.get("items") or [])
        if (
            event.subject == st["paper_id"]
            and event.type == pevents.PAPER_REVIEWED
            and event.data.get("job_id") == job_id
            and not event.data.get("aborted")
        ):
            rounds.append(
                {k: event.data.get(k) for k in ("round", "blockers", "majors", "minors", "open_blockers",
                                               "failed_reviewers", "dropped", "downgraded", "hidden_pieces")}
            )
            if event.data.get("panel") or event.data.get("disputed"):
                rounds[-1] |= {k: event.data.get(k) for k in ("panel", "disputed", "set_aside")}
    for summary in rounds:
        settled = accepted.get(summary["round"], set())
        for key in ("open_blockers", "disputed"):
            if key in summary:
                summary[key] = [i for i in summary[key] or [] if i not in settled]
    last = rounds[-1] if rounds else None
    if last is not None:
        papers = _papers(s)
        folder = papers.paper_dir(papers.get(st["paper_id"]))
        rnd = rv.read_round(folder, int(last["round"]))
        last = {
            **last,
            "revised": rv.round_has(folder, int(last["round"]), rv.RESPONSE_FILE),
            "unreadable": rnd is None,
            "items": [i.model_dump(mode="json") for i in rnd.items] if rnd is not None else [],
        }
    return {"done": len(rounds), "rounds": [int(r["round"]) for r in rounds], "last": last,
            "summaries": rounds}


def _r_build_current(s: ExploreServices, st: dict[str, Any]) -> dict[str, Any]:
    """Whether the last successful build is of the current sources (then its PDF is reviewed)."""
    gates = {str(g.get("gate")) for g in _papers(s).gates(st["paper_id"])}
    paper = _papers(s).get(st["paper_id"])
    last = paper.last_build
    # a paper still marked as being drafted is built again: the build moves it to "built"
    reviewable = paper.status in ("built", "revising", "reviewing")
    stale = any(g in ("build", "build_outdated") or g.startswith("template_") for g in gates)
    return {"current": reviewable and last is not None and last.ok and not stale}


def author_tokens(toml: Any) -> list[str]:
    """What identifies the paper's authors (paper.toml): names, e-mail addresses, ORCIDs, affiliations."""
    out: list[str] = []
    for author in getattr(toml, "authors", None) or []:
        for value in (author.name, *anonymity.whole_names(author.name), author.email, author.orcid, author.affiliation):
            if value and str(value).strip():
                out.append(str(value))
    return out


def _r_visible(s: ExploreServices, st: dict[str, Any]) -> dict[str, Any]:
    """What the PDF of the last build is (pages, hash, hidden text), and its text as the reviewers get it: that of the
    copy without the author names (:meth:`PaperService.anonymous_pdf`), where a line of the paper's own text that names
    an author reads :data:`~orange_core.papers.review.AUTHOR_BLOCK`."""
    from orange_core.papers.visible import extract_visible_text, number_lines

    papers = _papers(s)
    paper = papers.get(st["paper_id"])
    visible = extract_visible_text(papers.pdf_bytes(paper.id))  # the bytes whose hash was checked
    lines = extract_visible_text(papers.anonymous_pdf(paper.id, engine=st["engine"], timeout_s=st["timeout_s"])).lines()
    personal = rv.personal_lines([line for _p, line in lines], author_tokens(papers.read_toml(paper.id, sync=False)))
    lines = [(p, rv.AUTHOR_BLOCK if k in personal else line) for k, (p, line) in enumerate(lines)]
    numbered = number_lines(lines)
    return {
        "lines": [[p, line] for p, line in lines],
        "numbered": numbered[:TEXT_LIMIT],
        "truncated": len(numbered) > TEXT_LIMIT,
        "pages": len(visible.pages),
        "report": visible.report.model_dump(mode="json"),
        "pdf_sha256": visible.pdf_sha256,
        "sources_sha256": paper.last_build.sources_sha256 if paper.last_build else None,
        "redacted_lines": len(personal),
    }


def _section_of(rel: str, paper_dir: str) -> str | None:
    m = re.fullmatch(rf"{re.escape(paper_dir)}/sections/([a-z0-9_-]+)\.tex", rel)
    return m.group(1) if m else None


def _plain(line: str) -> str:
    """A source line reduced to its words, for a citing sentence shown to the citation reviewer."""
    text = re.sub(r"\\[A-Za-z]+\*?(\[[^\]]*\])?", " ", line)
    return " ".join(text.replace("{", " ").replace("}", " ").replace("~", " ").split())


def _r_inputs(s: ExploreServices, st: dict[str, Any], visible: dict[str, Any]) -> dict[str, Any]:
    """Everything the reviewers and Orange's own checks need for one round (module docstring, 3)."""
    from orange_core.experiments.service import ExperimentService
    from orange_core.papers.cite import check_citations
    from orange_core.papers.visible import extract_visible_text

    papers = _papers(s)
    paper = papers.get(st["paper_id"])
    toml = papers.read_toml(paper.id, sync=False)
    folder = papers.paper_dir(paper)
    lint = papers.lint_numbers(paper.id, record=False)
    used = set(lint.keys_used)
    values = [v for v in papers.values(paper.id, write=False).values if v.key in used]
    experiments = ExperimentService(s.workspace)
    runs: list[dict[str, Any]] = []
    for run_id in sorted({v.run_id for v in values}):
        try:
            run = experiments.get_run(run_id)
        except OrangeError:
            continue
        record = experiments.run_record(run_id)
        prov = record.provenance if record is not None else None
        runs.append(
            {
                "id": run.id,
                "experiment": run.experiment_id,
                "point": run.point_id,
                "status": run.status,
                "exit_code": run.exit_code,
                "mark": run.mark.value,
                "provenance": run.provenance,
                "missing_provenance": list(run.missing_provenance),
                "seeds": dict(run.seeds),
                "git_commit": (prov.git_commit or "")[:12] if prov is not None else "",
                "git_dirty": prov.git_dirty if prov is not None else None,
                "backend": run.backend_id or "",
            }
        )
    value_rows = [
        {"key": v.key, "text": v.text, "name": v.name, "split": v.split, "seed": v.seed, "step": v.step,
         "run": v.run_id, "value": v.value, "unit": v.ledger_unit, "source": f"{v.source_file}:{v.source_line or '?'}"}
        for v in values
    ]  # fmt: skip
    raw = [
        {"file": r.file, "line": r.line, "text": r.text, "section": _section_of(r.file, paper.dir)}
        for r in lint.raw
    ]
    findings = [
        {"file": f.file, "line": f.line, "number": f.number, "code": f.code, "section": _section_of(f.file, paper.dir)}
        for f in lint.findings
    ]
    # claims of the confirmed outline
    claims: list[dict[str, Any]] = []
    try:
        outline = json.loads(paper_files.read_text(folder, folder / "outline.json")).get("outline") or {}
        for c in outline.get("claims") or []:
            if isinstance(c, dict) and c.get("id"):
                claims.append(
                    {"id": str(c["id"]).upper(), "text": str(c.get("text") or ""), "kind": c.get("kind"),
                     "status": c.get("status"), "section": c.get("section"),
                     "support": [f"{x.get('kind')}:{x.get('ref')}" for x in c.get("support") or [] if isinstance(x, dict)]}
                )  # fmt: skip
    except (OSError, ValueError, AttributeError, PaperFileLink):  # a linked outline.json is not read
        claims = []
    # rigor checklist: what the verification of the paper's points recorded
    rigor = []
    for item in RigorItem:
        states = []
        for pid in toml.points:
            point = s.workspace.state.points.get(pid)
            value = getattr(point, "rigor", {}).get(item) if point is not None else None
            states.append(f"{pid} {'pass' if value is True else 'fail' if value is False else 'unknown'}")
        rigor.append({"item": item.value, "label": t(f"points.rigor.{item.value}", "en"), "points": states})
    # citations: metadata, verification, abstract, the citing sentences
    body = papers._body(paper, toml)
    library = {e.citekey: e for e in Library.for_workspace(s.workspace).list()}
    report = check_citations(body, library.values())
    contexts: dict[str, list[dict[str, Any]]] = {}
    for rel, text in body:
        for number, line in enumerate(text.splitlines(), start=1):
            for m in re.finditer(r"\[@([^\]]+)\]", line):
                for key in re.findall(r"@([^\s;,\]]+)", "@" + m.group(1)):
                    slot = contexts.setdefault(key, [])
                    if len(slot) < 3:
                        slot.append({"section": _section_of(rel, paper.dir), "file": rel, "line": number,
                                     "sentence": _plain(line)[:400]})  # fmt: skip
    citations = []
    for key in report.cited:
        entry = library.get(key)
        if entry is None:
            citations.append({"citekey": key, "known": False, "contexts": contexts.get(key, [])})
            continue
        csl = entry.csl or {}
        authors = [a.get("family") or a.get("literal") or "" for a in csl.get("author") or [] if isinstance(a, dict)]
        record = entry.verification
        citations.append(
            {
                "citekey": key,
                "known": True,
                "title": entry.title,
                "year": entry.year,
                "authors": [a for a in authors if a][:5],
                "venue": csl.get("container-title") or "",
                "doi": csl.get("DOI") or "",
                "verified": entry.verified,
                "method": record.method.value if record is not None else None,
                "issues": [i.code.value for i in record.issues] if record is not None else [],
                "retracted": entry.retracted,
                "abstract": str(csl.get("abstract") or "")[:1500],
                "contexts": contexts.get(key, []),
            }
        )
    citation_findings = [
        {"code": f.code, "file": f.file, "line": f.line, "citekey": f.citekey,
         "section": _section_of(f.file, paper.dir)}
        for f in report.findings if f.code not in ("raw_cite_command", "malformed_citation")
    ]  # fmt: skip
    # the AI-use statement: when it belongs in the PDF, it must be visible there
    prepared = papers._prepare(paper, toml)
    disclosure = prepared.disclosure
    expected = bool(disclosure.include and disclosure.in_paper and disclosure.text)
    first = re.split(r"(?<=[.。!?！？])\s*", disclosure.text.strip(), maxsplit=1)[0] if expected else ""
    lines = visible["lines"]
    if rv.personal_lines([first], author_tokens(toml)):  # there it reads AUTHOR_BLOCK
        lines = extract_visible_text(papers.pdf_bytes(paper.id)).lines()
    quotes = rv.QuoteIndex([line for _p, line in lines])
    last = paper.last_build
    out: dict[str, Any] = {
        "values": value_rows,
        "runs": runs,
        "lint": {"findings": findings, "raw": raw},
        "claims": claims,
        "rigor": rigor,
        "citations": citations,
        "citekeys": list(report.cited),
        "citation_findings": citation_findings,
        "hidden": visible["report"],
        "build": {
            "undefined_citations": last.undefined_citations if last else 0,
            "undefined_references": last.undefined_references if last else 0,
        },
        "disclosure": {
            "expected_in_pdf": expected,
            "visible": (quotes.find(first[:120]) is not None) if expected else True,
        },
    }
    from orange_core.papers import cite_support as cs
    from orange_core.papers.cite_support_schemas import CiteSupportReport

    cs_report_path = folder / cs.CITE_SUPPORT_DIR / cs.REPORT_JSON
    if cs_report_path.exists() or cs_report_path.is_symlink():
        try:
            paper_files.check_folder(folder, folder / cs.CITE_SUPPORT_DIR, paper=paper.id)
            raw_cs = paper_files.read_text(folder, cs_report_path, paper=paper.id)
            CiteSupportReport.model_validate(json.loads(raw_cs))
            fresh = cs.fresh_items(papers, paper.id, s.prompts.get(cs.PROMPT_ID).ref)
        except Exception as exc:
            log.warning("ignoring unreadable cite-support report for %s: %s", paper.id, exc)
            fresh = []
        if fresh:
            out["cite_support"] = [item.model_dump(mode="json") for item in fresh]
    return out


def _context(st: dict[str, Any], inputs: dict[str, Any], visible: dict[str, Any]) -> rv.EvidenceContext:
    runs = {r["id"] for r in inputs.get("runs") or []} | {v["run"] for v in inputs.get("values") or []}
    return rv.EvidenceContext(
        sections=[n for n, _h in st.get("sections") or []],
        value_keys={v["key"] for v in inputs.get("values") or []},
        runs=runs,
        citekeys=set(inputs.get("citekeys") or []),
        claims={c["id"] for c in inputs.get("claims") or []},
        rigor={r["item"] for r in inputs.get("rigor") or []},
        quotes=rv.QuoteIndex([line for _p, line in visible.get("lines") or []]),
    )


def settle_round(
    st: dict[str, Any],
    inputs: dict[str, Any],
    visible: dict[str, Any],
    methods: dict[str, Any] | None,
    citations: dict[str, Any] | None,
    *,
    round_no: int,
    job_id: str | None,
    created_at: str,
    external: bool = False,
    panel: list[dict[str, Any]] | None = None,
    chair: dict[str, Any] | None = None,
    carried: list[dict[str, Any]] | None = None,
) -> ReviewRound:
    """The round's file from the reviewer results (pure): settled items, Orange's checks, the checklist.
    With the review panel ``panel`` holds its reviewers' results (``methods`` is ignored) and ``chair``
    the area chair's (``None``: there was nothing to merge), ``carried`` the unsettled disputed blockers
    of the job's previous round."""
    ctx = _context(st, inputs, visible)
    items: list[ReviewItem] = []
    dropped: list[dict[str, Any]] = []
    reviewers: dict[str, dict[str, Any]] = {}
    checklist = []
    set_aside: list[ReviewItem] = []
    extra: dict[str, Any] = {}  # the statistics only the panel has
    lowered = 0  # panel items Orange lowered, counted before they are merged
    rejected = 0
    single = [("methods", methods), ("citations", citations)]
    if panel:
        single = single[1:]
        reviews = rp.settle_reviews(panel, ctx)
        refs = list(st.get("panel") or [])
        for review in reviews:
            number = review.number
            if review.status == "ok":
                info = {"status": "ok", "number": number, "model": review.model, "prompt_ref": review.prompt_ref,
                        "summary": review.summary, "proposed": review.proposed}  # fmt: skip
            else:  # which model it was, although it did not answer
                model = review.model or (refs[number - 1] if number <= len(refs) else None)
                info = {"status": "failed", "number": number, "error": review.error, "model": model}
            reviewers[f"methods_{number}"] = info
            dropped += review.dropped
            lowered += sum(1 for i in review.items if i.downgraded)
            rejected += sum(len(i.rejected_evidence) for i in review.items)
        draft = None
        if chair is None:
            reviewers["area_chair"] = {"status": "skipped"}
        elif chair.get("error") or not chair.get("output"):
            reviewers["area_chair"] = {"status": "failed", "error": (chair.get("error") or {}).get("code"),
                                       "model": chair.get("model")}  # fmt: skip
        else:
            draft = AreaChairDraft.model_validate(chair["output"])
            reviewers["area_chair"] = {"status": "ok", "model": chair.get("model"),
                                       "prompt_ref": chair.get("prompt_ref"),
                                       "summary": " ".join(draft.assessment.split())[:1500]}  # fmt: skip
        merged = rp.merge(reviews, draft)
        items += merged.items
        set_aside = merged.set_aside
        checklist = rp.merge_checklist(reviews)
        extra = {
            "raised": sum(len(x.items) for x in reviews),
            "set_aside": len(set_aside),
            **merged.stats,
        }
    for role, res in single:
        if res is None:
            continue
        if res.get("error") or not res.get("output"):
            reviewers[role] = {"status": "failed", "error": (res.get("error") or {}).get("code"), "model": res.get("model")}
            continue
        out = res["output"]
        kept, lost = rv.settle_items(role, out.get("items") or [], ctx)
        items += kept
        dropped += [{**d, "origin": role} for d in lost]
        if role == "methods":
            checklist = rv.settle_checklist(out.get("checklist") or [], ctx)
        reviewers[role] = {
            "status": "ok", "model": res.get("model"), "prompt_ref": res.get("prompt_ref"),
            "summary": " ".join(str(out.get("summary") or "").split())[:1500], "proposed": len(out.get("items") or []),
        }  # fmt: skip
    if panel or carried:
        methods_items = [i for i in items if i.origin == "methods"]
        again = rp.carry(carried or [], methods_items, ctx.quotes, len(methods_items) + len(set_aside) + 1)
        items += again
        extra.update(carried=len(again), disputed=[i.id for i in items if i.ac == "disputed"])
    failed = [{"role": role, "error": info.get("error")} for role, info in reviewers.items() if info.get("status") == "failed"]
    checks = rv.check_items(inputs, language=st.get("locale") or "en", external=external, failed=failed)
    items = sorted(items + checks, key=lambda i: ("blocker", "major", "minor").index(i.severity))
    counts = rv.severity_counts(items)
    hidden = dict(visible.get("report") or {})
    hidden.pop("samples", None)
    downgraded = sum(1 for i in items if i.downgraded)
    rejected_evidence = sum(len(i.rejected_evidence) for i in items)
    if panel:  # the reviewers' own items, not the merged ones
        others = [i for i in items if i.origin != "methods"]
        downgraded = lowered + sum(1 for i in others if i.downgraded)
        rejected_evidence = rejected + sum(len(i.rejected_evidence) for i in others)
    return ReviewRound(
        paper_id=st["paper_id"],
        round=round_no,
        job_id=job_id,
        external=external,
        kind="external_review_aid" if external else "pre_submission_self_check",
        created_at=created_at,
        pdf_sha256=visible.get("pdf_sha256"),
        sources_sha256=visible.get("sources_sha256"),
        reviewers=reviewers,
        hidden_text={**hidden, "truncated": bool(visible.get("truncated"))},
        items=items,
        checklist=checklist,
        stats={
            "proposed": sum(int(r.get("proposed") or 0) for r in reviewers.values()),
            "kept": sum(1 for i in items if i.origin != "check"),
            "checks": len(checks),
            "downgraded": downgraded,
            "dropped": len(dropped),
            "rejected_evidence": rejected_evidence,
            "by_severity": counts,
            "failed_reviewers": [f["role"] for f in failed],
            "redacted_lines": int(visible.get("redacted_lines") or 0),
            **extra,
        },
        dropped=dropped,
        panel=len(panel or []),
        set_aside=set_aside,
    )


def write_round_files(
    folder: Path,
    rnd: ReviewRound,
    visible: dict[str, Any],
    locale: str,
    title: str = "",
    *,
    root: Path | None = None,
    paper: str | None = None,
) -> str:
    """Write ``review.json``, ``review.md``, ``visible-text.txt`` and ``hidden-text.json`` into
    ``folder`` (each atomically and ``fsync``-ed, never through a link: :mod:`~orange_core.papers.files`);
    returns the Markdown. ``root`` is the folder the files must stay in — the paper folder of a review
    job (``folder`` is its ``reviews/round-<N>/``; a ``reviews/`` or ``round-<N>/`` that is a link is
    refused, ``papers.file_link``, before anything is written), by default ``folder`` itself (the results
    folder of an external review)."""
    root = folder if root is None else root
    paper_files.check_folder(root, folder, paper=paper)
    markdown = rv.render_review_md(rnd, locale, title=title)
    files = {
        rv.ROUND_FILE: json.dumps(rnd.model_dump(mode="json"), ensure_ascii=False, indent=2) + "\n",
        rv.ROUND_MD: markdown,
        rv.TEXT_FILE: str(visible.get("numbered") or "") + "\n",
        rv.HIDDEN_FILE: json.dumps(visible.get("report") or {}, ensure_ascii=False, indent=2) + "\n",
    }
    for name, text in files.items():
        paper_files.write_text(root, folder / name, text, paper=paper)
    return markdown


def _r_record(
    s: ExploreServices,
    st: dict[str, Any],
    job_id: str,
    round_no: int,
    visible: dict[str, Any],
    inputs: dict[str, Any],
    methods: dict[str, Any] | None,
    citations: dict[str, Any],
    created_at: str,
    idem: str,
    panel: list[dict[str, Any]] | None = None,
    chair: dict[str, Any] | None = None,
    carried: dict[str, Any] | None = None,
) -> dict[str, Any]:
    papers = _papers(s)
    paper = papers.get(st["paper_id"])
    rnd = settle_round(
        st, inputs, visible, methods, citations, round_no=round_no, job_id=job_id, created_at=created_at,
        panel=panel, chair=chair, carried=_unaccepted(s, paper.id, carried),
    )  # fmt: skip
    paper_dir = papers.paper_dir(paper)
    folder = rv.round_dir(paper_dir, round_no)
    write_round_files(folder, rnd, visible, st["locale"], st["title"], root=paper_dir, paper=paper.id)
    counts = rv.severity_counts(rnd.items)
    blockers = rv.open_blockers(rnd.items)
    summary = {
        "blockers": counts["blocker"],
        "majors": counts["major"],
        "minors": counts["minor"],
        "open_blockers": blockers,
        "dropped": len(rnd.dropped),
        "downgraded": int(rnd.stats.get("downgraded") or 0),
        "hidden_pieces": blocking_pieces(rnd.hidden_text.get("pieces")),  # clipped_figure apart
        "failed_reviewers": [k for k, v in rnd.reviewers.items() if v.get("status") == "failed"],
        "sources_sha256": rnd.sources_sha256,
        "pdf_sha256": rnd.pdf_sha256,
        "path": f"{paper.dir}/{rv.REVIEWS_DIR}/round-{round_no}",
    }
    panel_keys: tuple[str, ...] = ()
    if rnd.panel or rnd.stats.get("disputed"):
        summary |= {
            "panel": rnd.panel,
            "disputed": list(rnd.stats.get("disputed") or []),
            "set_aside": len(rnd.set_aside),
        }
        panel_keys = ("panel", "disputed", "set_aside")
    if not papers._replayed(idem):  # a step that runs twice records once
        current = papers.get(paper.id)
        if current.status != "reviewing" or current.review_round != round_no:
            from orange_core.papers.states import InvalidPaperTransition

            raise InvalidPaperTransition(
                f"review round {round_no} of paper {paper.id} is no longer open",
                details={"status": current.status, "action": "finish_review", "reason": "round_not_open",
                         "round": round_no, "open_round": current.review_round},
            )  # fmt: skip
        papers.finish_review(paper.id, actor=Actor.agent("reviewer"), idem=idem, job_id=job_id, summary=summary)
    return {
        "round": round_no,
        **{k: summary[k] for k in ("blockers", "majors", "minors", "open_blockers", "dropped", "downgraded", "hidden_pieces",
                                   "failed_reviewers", *panel_keys)},
        "items": [i.model_dump(mode="json") for i in rnd.items],
        "revised": False,
    }  # fmt: skip


def _unaccepted(s: ExploreServices, paper_id: str, carried: dict[str, Any] | None) -> list[dict[str, Any]]:
    """``carried`` (``{round, items}``: the disputed blockers of the job's previous round) without the
    items the user accepted for that round, each with the round that first raised it. Read from the
    events, so a step that runs again after its round was recorded answers the same."""
    from orange_core.papers import events as pevents

    if not carried:
        return []
    number = int(carried["round"])
    accepted: set[str] = set()
    for event in s.workspace.events.effective_events():
        if (
            event.subject == paper_id
            and event.type == pevents.PAPER_REVIEW_ACCEPTED
            and event.data.get("round") == number
        ):
            accepted.update(event.data.get("items") or [])
    return [
        {**item, "carried_from": item.get("carried_from") or number}
        for item in carried["items"]
        if item["id"] not in accepted
    ]


async def _r_llm(s: ExploreServices, spec: LlmSpec, paper_id: str, round_no: int, key: str) -> dict[str, Any]:
    """A reviewer's (or the area chair's) call, recorded in the AI-use ledger inside the same durable
    step, so an answered call of a round that is later aborted is still there."""
    res = await _llm_step(s, spec)
    _record_review_use(_papers(s), spec, paper_id, round_no, key, res)
    return res


def _record_review_use(
    papers: Any, spec: LlmSpec, paper_id: str, round_no: int, key: str, res: dict[str, Any]
) -> None:
    """One AI-use entry per answered call (``target: review``: kept out of the disclosure statement,
    :mod:`orange_core.papers.aiuse`). The entry id comes from the step's idempotency key."""
    if not res.get("model"):  # nobody answered
        return
    prompt_id, version = _prompt_version(res.get("prompt_ref"))
    refused = ", answer refused" if res.get("error") else ""
    papers.record_ai_use(
        paper_id,
        target="review",
        ref=f"{rv.REVIEWS_DIR}/round-{round_no}/{rv.ROUND_FILE}",
        model=res["model"],
        action="reviewed",
        prompt_id=prompt_id or spec.prompt_id,
        prompt_version=version,
        note=f"review job {spec.job_id}, round {round_no}{refused}: {key}",
        actor=Actor.agent(spec.role),
        entry_id=f"aiu_{hashlib.sha256(f'{spec.idem}:ai-use'.encode()).hexdigest()[:24]}",
    )


def _r_begin(
    s: ExploreServices, st: dict[str, Any], job_id: str, rounds_done: int, idem: str
) -> dict[str, Any]:
    """Open the next round (``paper.review_started``); a round another job left open is closed as
    aborted first, one this job left open (an interrupted attempt) is closed the same way."""
    papers = _papers(s)
    paper = papers.get(st["paper_id"])
    opened = s.workspace.events.get_by_idem(idem)
    if opened is not None:  # this step ran before (and opened its round): never abort that round
        before = s.workspace.events.get_by_idem(f"{idem}:abort")
        return {"round": int(opened.data.get("round") or paper.review_round),
                "aborted": int(before.data["round"]) if before is not None and before.data.get("round") else None}  # fmt: skip
    aborted = None
    if paper.status == "reviewing":
        aborted = paper.review_round
        papers.finish_review(paper.id, actor=Actor.system("review"), idem=f"{idem}:abort", aborted=True)
    fresh = papers.start_review(
        paper.id, actor=Actor.agent("reviewer"), idem=idem, job_id=job_id, rounds_done=rounds_done,
        max_rounds=int(st["rounds"]),
    )  # fmt: skip
    return {"round": fresh.review_round, "aborted": aborted}


def _r_abort(s: ExploreServices, paper_id: str, job_id: str, idem: str) -> bool:
    """Close a round this job left open (the job stopped while reviewing) as aborted."""
    from orange_core.papers import events as pevents

    papers = _papers(s)
    try:
        paper = papers.get(paper_id)
    except OrangeError:
        return False
    if paper.status != "reviewing":
        return False
    started = None
    for event in s.workspace.events.effective_events():
        if event.subject == paper_id and event.type == pevents.PAPER_REVIEW_STARTED:
            started = event
    if started is None or started.data.get("job_id") != job_id:
        return False
    papers.finish_review(paper_id, actor=Actor.system("review"), idem=idem, job_id=job_id, aborted=True)
    return True


def _r_revise_input(s: ExploreServices, st: dict[str, Any], name: str) -> dict[str, Any]:
    papers = _papers(s)
    if blocked := papers.writing_policy_block(st["paper_id"]):
        return {"blocked": blocked}
    paper = papers.get(st["paper_id"])
    folder = papers.paper_dir(paper)
    try:  # a linked section file is refused (papers.file_link): its content never reaches the reviser
        text = paper_files.read_text(folder, folder / f"sections/{name}.tex", paper=paper.id)
    except (OSError, UnicodeDecodeError):
        text = ""
    scaffold = text == section_file(paper.id, name, st["language"])
    body = "" if scaffold else section_body(text)
    too_long = len(body) > REVISE_LIMIT  # never shown cut: the revision replaces the whole body
    return {
        "existing": "" if too_long else body,
        "too_long": too_long,
        "chars": len(body),
        "file_sha256": _sha(text),
        # what the save step compares the revision with: never the file it may already have written
        "body_sha256": _sha(section_body(text).strip()),
        "author_raw": dict(raw_spans(text)),
        "author_defs": dict(definition_spans(text)),  # the author's definitions a revision may keep
    }


def _r_save_revision(
    s: ExploreServices,
    st: dict[str, Any],
    name: str,
    items: list[dict[str, Any]],
    res: dict[str, Any],
    current: dict[str, Any],
    job_id: str,
    round_no: int,
    idem: str,
) -> dict[str, Any]:
    """Save a revised section through the writing gates; map every item to its change. An unsafe
    revision is discarded (``rejected``: the section stays as it was); so is every revision of a
    section too long to be shown whole (``too_long``); a section that carries the authors' personal
    data is not revised (``personal_data``); a section the authors edited after the input step read it is
    kept as they wrote it (``edited``). Whether the revision changed the section is decided against the
    text the input step read (``body_sha256``), so a re-executed step answers the same."""
    papers = _papers(s)
    lang = st["language"]
    heading = dict((n, h) for n, h in st["sections"]).get(name, name)
    models = [ReviewItem.model_validate(i) for i in items]
    folder = papers.paper_dir(papers.get(st["paper_id"]))

    def done(result: dict[str, Any]) -> dict[str, Any]:
        result = {"section": name, "heading": heading, **result}
        _r_partial_put(folder, job_id, round_no, result)
        return result

    blocked = current.get("blocked") or (
        None if papers._replayed(idem) else papers.writing_policy_block(st["paper_id"])
    )
    if blocked:
        return done({
            "status": "venue_policy",
            "blocked": blocked,
            "responses": rv.settle_responses(models, [], changed=False),
        })
    if current.get("too_long"):
        return done({"status": "too_long", "responses": rv.settle_responses(models, [], changed=False)})
    if (res.get("error") or {}).get("code") == "personal_data":
        return done({"status": "personal_data", "responses": rv.settle_responses(models, [], changed=False)})
    output = res.get("output") or {}
    if res.get("error") or not output:
        return done({"status": "failed", "responses": rv.settle_responses(models, [], changed=False)})
    notes = [" ".join(str(n).split())[:500] for n in output.get("notes") or [] if str(n).strip()][:5]
    ctx = _section_context(s, st, name, current.get("author_raw"), current.get("author_defs"))
    todos = _todos(lang)
    checked = settle_section(clean_model_text(str(output.get("body") or "")), ctx, todos)
    text = _compose(st, name, heading, checked.text, job_id)
    if checked.replaced or check_section(text, ctx):
        # unsafe (a \def, \input, … — perhaps copied from an injected item): the reviewed section
        # stays as it was; nothing of the revision is saved
        return done({"status": "rejected", "responses": rv.settle_responses(models, [], changed=False),
                     "notes": notes, "neutralized": checked.neutralized})  # fmt: skip
    if current.get("body_sha256") is not None:
        # against the section as the input step read it: a re-executed step (at least once, ARCHITECTURE
        # §6) finds the file it already wrote, and that is no reason to call the revision "unchanged"
        changed = _sha(section_body(text).strip()) != current["body_sha256"]
    else:  # the input step of an older attempt recorded no body hash: the file it read
        try:
            before = paper_files.read_text(folder, folder / f"sections/{name}.tex")
        except (OSError, UnicodeDecodeError):
            before = ""
        changed = section_body(before).strip() != section_body(text).strip()
    responses = rv.settle_responses(models, output.get("responses") or [], changed=changed)
    if not changed:
        return done({"status": "unchanged", "responses": responses, "notes": notes})
    prompt_id, version = _prompt_version(res.get("prompt_ref"))
    ids = ", ".join(i.id for i in models)
    note = f"review job {job_id}, round {round_no}: revised for {ids}"
    if checked.neutralized:
        note += f"; {checked.neutralized} construct(s) replaced by a to-do marker"
    raw_removed = _raw_removed(ctx, text)
    if raw_removed:
        note += f"; {raw_removed} number(s) the author asserted with \\orangeraw removed"
    try:
        papers.write_section(
            st["paper_id"],
            name,
            text,
            actor=Actor.agent("section_writer"),
            ai_use={
                "model": res.get("model") or "unknown",
                "prompt_id": prompt_id,
                "prompt_version": version,
                "action": "revised",
                "note": note,
            },
            idem=idem,
            job_id=job_id,
            # the file as the input step read it (a file that already holds this revision, written by
            # an earlier execution of this step, is accepted too)
            expected_sha256=current.get("file_sha256"),
        )
    except ConflictError:
        # the authors edited the section while the reviser worked on it: their text is kept
        return done({"status": "edited", "responses": rv.settle_responses(models, [], changed=False), "notes": notes})
    return done({
        "status": "revised",
        "responses": responses,
        "notes": notes,
        "neutralized": checked.neutralized,
        "todos": text.count("\\todo{"),
        "raw_removed": raw_removed,
    })  # fmt: skip


def _r_section_sha(folder: Path, name: str) -> str | None:
    """SHA-256 of a section file's text, ``None`` when it cannot be read — or is a link (never followed)."""
    try:
        return _sha(paper_files.read_text(folder, folder / f"sections/{name}.tex"))
    except (OSError, UnicodeDecodeError, PaperFileLink):
        return None


def _r_partial_put(folder: Path, job_id: str, round_no: int, result: dict[str, Any]) -> None:
    """Record what the revision of one section did (``response.partial.json``): a job that stops during
    the revision and resumes does not revise that section again. Written through
    :mod:`~orange_core.papers.files`: a linked ``reviews/`` or ``round-<N>/`` is refused
    (``papers.file_link``)."""
    path = rv.round_folder(folder, round_no) / rv.PARTIAL_FILE
    data = _r_partial_read(folder, round_no, job_id)
    data[result["section"]] = {**result, "file_sha256": _r_section_sha(folder, result["section"])}
    text = json.dumps({"job_id": job_id, "sections": data}, ensure_ascii=False, indent=2) + "\n"
    paper_files.write_text(folder, path, text)


def _r_partial_read(folder: Path, round_no: int, job_id: str) -> dict[str, dict[str, Any]]:
    try:
        raw = json.loads(rv.read_round_text(folder, round_no, rv.PARTIAL_FILE) or "")
    except ValueError:
        return {}
    if not isinstance(raw, dict) or raw.get("job_id") != job_id or not isinstance(raw.get("sections"), dict):
        return {}
    return {k: v for k, v in raw["sections"].items() if isinstance(v, dict)}


def _r_revised_before(s: ExploreServices, st: dict[str, Any], job_id: str, round_no: int) -> dict[str, dict[str, Any]]:
    """The sections an earlier attempt of this job already revised for this round, unchanged since
    (their recorded results are reused; a section whose call failed is tried again)."""
    papers = _papers(s)
    folder = papers.paper_dir(papers.get(st["paper_id"]))
    out = {}
    for name, result in _r_partial_read(folder, round_no, job_id).items():
        if result.get("status") in ("failed", "venue_policy"):
            continue
        sha = _r_section_sha(folder, name)
        if sha is not None and sha == result.get("file_sha256"):
            out[name] = {k: v for k, v in result.items() if k != "file_sha256"}
    return out


def _r_write_response(
    s: ExploreServices,
    st: dict[str, Any],
    job_id: str,
    round_no: int,
    sections: list[dict[str, Any]],
    unassigned: list[str],
) -> str:
    from orange_core.papers.review_schemas import ReviewResponse

    papers = _papers(s)
    paper_dir = papers.paper_dir(papers.get(st["paper_id"]))
    folder = rv.round_folder(paper_dir, round_no, paper=st["paper_id"])  # a linked folder: papers.file_link
    response = ReviewResponse(
        paper_id=st["paper_id"], round=round_no, job_id=job_id, sections=sections, unassigned=unassigned
    ).model_dump(mode="json")  # type: ignore[arg-type]
    for name, text in (
        (rv.RESPONSE_FILE, json.dumps(response, ensure_ascii=False, indent=2) + "\n"),
        (rv.RESPONSE_MD, rv.render_response_md(response, st["locale"])),
    ):
        paper_files.write_text(paper_dir, folder / name, text, paper=st["paper_id"])
    paper_files.remove_file(paper_dir, folder / rv.PARTIAL_FILE)
    return f"{st['dir']}/{rv.REVIEWS_DIR}/round-{round_no}/{rv.RESPONSE_FILE}"


def _r_report(s: ExploreServices, st: dict[str, Any], job_id: str, payload: dict[str, Any], idem: str) -> str:
    from orange_core.papers.review_report import render_review_report

    text = render_review_report(st, job_id, payload)
    rel = _write_report(s, st, job_id, text)  # never through a link (papers.file_link)
    s.workspace.commit(
        NewEvent(
            type=xev.REPORT_GENERATED,
            actor=Actor.agent("reporter"),
            subject=job_id,
            data={"path": rel, "sha256": _sha(text), "job_id": job_id, "points": 0, "kind": "review",
                  "paper_id": st["paper_id"]},
            idem=idem,
        )
    )  # fmt: skip
    return rel


# ============================================================================================
# prompt inputs (pure)
# ============================================================================================


def _paper_block(st: dict[str, Any], *, external: bool = False) -> str:  # i18n: allow — prompt input (English by design, plan §5.13)
    lines = [
        f"Id: {st.get('paper_id') or '-'}",
        f"Title: {fence(st.get('title'), limit=500)}",
        f"Type: {st.get('type') or 'unknown'}",
        f"Language: {t('papers.language.' + st['language'], 'en') if st.get('language') else 'unknown'}",
        f"Venue: {fence(st.get('venue'), limit=120)}",
        "Manuscript: "
        + ("someone else's manuscript (no evidence ledger, no library: judge from the text alone)"
           if external else "the authors' own paper, written with Orange"),
    ]  # fmt: skip
    if st.get("type") and st["type"] != "empirical" and not external:
        lines.append("This paper type has no experiments; its claims rest on citations and arguments.")
    return "\n".join(lines)


def _values_block(inputs: dict[str, Any]) -> str:  # i18n: allow — prompt input (English by design, plan §5.13)
    values = inputs.get("values") or []
    if not values:
        return "No ledger values are printed in this paper."
    lines = ["Values the paper prints (\\ov keys):"]
    for v in values:
        meta = "; ".join(
            x for x in (
                f"metric {fence(v.get('name'), limit=120)}",
                f"split {fence(v['split'], limit=60)}" if v.get("split") else None,
                f"seed {v['seed']}" if v.get("seed") is not None else None,
                f"step {v['step']}" if v.get("step") is not None else None,
                f"run {v['run']}",
                f"ledger value {v.get('value')}" + (f" {fence(v.get('unit'), limit=20)}" if v.get("unit") else ""),
                f"from {fence(v.get('source'), limit=200)}",
            ) if x
        )  # fmt: skip
        lines.append(f"- ledger:{v['key']} prints {fence(v.get('text'), limit=80)} ({meta})")
    lines.append("")
    lines.append("Runs behind them:")
    for r in inputs.get("runs") or []:
        missing = ", ".join(r.get("missing_provenance") or []) or "none"
        seeds = ", ".join(f"{k}={v}" for k, v in (r.get("seeds") or {}).items()) or "none recorded"
        dirty = {True: "uncommitted changes", False: "clean", None: "unknown"}[r.get("git_dirty")]
        lines.append(
            f"- run:{r['id']} (experiment {r.get('experiment')}, point {r.get('point') or '-'}): status {r.get('status')}, "
            f"exit code {r.get('exit_code')}, mark {r.get('mark')}, provenance {r.get('provenance')} (missing: {missing}), "
            f"seeds {seeds}, git commit {r.get('git_commit') or 'unknown'} ({dirty})"
        )
    return "\n".join(lines)


def _raw_block(inputs: dict[str, Any]) -> str:
    raw = (inputs.get("lint") or {}).get("raw") or []
    if not raw:
        return "none"
    return "\n".join(
        f"- section {r.get('section') or '-'}, source line {r.get('line')}: {fence(r.get('text'), limit=80)}" for r in raw[:50]
    )


def _claims_block(inputs: dict[str, Any]) -> str:
    claims = inputs.get("claims") or []
    if not claims:
        return "none (no confirmed outline with claims)"
    return "\n".join(
        f"- claim:{c['id']} ({c.get('kind')}, {c.get('status')}, section {c.get('section') or '-'}): "
        f"{fence(c.get('text'), limit=600)}" + (f" — support: {', '.join(c['support'])}" if c.get("support") else "")
        for c in claims
    )


def _rigor_block(inputs: dict[str, Any]) -> str:
    return "\n".join(
        f"- rigor:{r['item']}: {r['label']}" + (f" (recorded for the points: {', '.join(r['points'])})" if r.get("points") else "")
        for r in inputs.get("rigor") or []
    )


def _citations_block(inputs: dict[str, Any]) -> str:  # i18n: allow — prompt input (English by design, plan §5.13)
    items = inputs.get("citations") or []
    if not items:
        return "The paper cites no work."
    support_items = [x for x in inputs.get("cite_support") or [] if isinstance(x, dict)]
    by_citekey: dict[str, list[dict[str, Any]]] = {}
    for sv in support_items:
        key = str(sv.get("citekey") or "")
        if key:
            by_citekey.setdefault(key, []).append(sv)
    out = []
    if support_items:
        out.append(
            "Note: citation-support verdicts below come from an automated check and may be wrong; "
            '"not found" on an abstract is weak evidence.'
        )
    for c in items[:200]:
        if not c.get("known"):
            out.append(f"[@{c['citekey']}] not in the library (unknown citekey)")
            continue
        meta = "; ".join(str(x) for x in (c.get("year"), ", ".join(c.get("authors") or []), c.get("venue")) if x)
        status = ("verified" + (f" ({c['method']})" if c.get("method") else "")) if c.get("verified") else "NOT verified"
        if c.get("retracted") is True:
            status += ", RETRACTED"
        if c.get("issues"):
            status += ", issues: " + ", ".join(c["issues"])
        out.append(f"cite:{c['citekey']} {fence(c.get('title'), limit=300)} ({fence(meta, limit=300)}) — {status}")
        if c.get("abstract"):
            out.append(f"  Abstract: {fence(c['abstract'], limit=1500)}")
        for ctx in c.get("contexts") or []:
            out.append(f"  Cited in {ctx.get('section') or '-'}: {fence(ctx.get('sentence'), limit=400)}")
        for sv in by_citekey.get(c["citekey"], []):
            basis = sv.get("basis") or "none"
            verdict = sv.get("verdict") or "cannot_check"
            if sv.get("weak_reason"):
                extra = f", weak:{sv['weak_reason']}"
            elif sv.get("reason"):
                extra = f", reason:{sv['reason']}"
            else:
                extra = ""
            where = f"{sv.get('file')}:{sv.get('line')}" if sv.get("file") else ""
            sent = " ".join(str(sv.get("sentence") or "").split())[:200]
            detail = sv.get("quote") or sv.get("explanation") or ""
            parts = [f"{verdict} ({basis}{extra})"]
            if where:
                parts.append(f"[{where}]")
            if sent:
                parts.append(f'"{sent}"')
            prefix = " ".join(parts)
            line = f"{prefix}: {detail}" if detail else prefix
            out.append(f"  Support check: {fence(line, limit=700)}")
    return "\n".join(out)


def _findings_block(inputs: dict[str, Any]) -> str:
    found = inputs.get("citation_findings") or []
    if not found:
        return "none"
    return "\n".join(
        f"- {f['code']}" + (f" cite:{f['citekey']}" if f.get("citekey") else "") + f" (section {f.get('section') or '-'})"
        for f in found[:100]
    )


def _sections_list(st: dict[str, Any]) -> str:
    sections = [(n, h) for n, h in st.get("sections") or [] if not anonymity.thanks(n)]  # not in the text they read
    return "\n".join(f"- {n}: {h}" for n, h in sections) or "unknown (use null)"


def reviewer_vars(
    st: dict[str, Any], inputs: dict[str, Any], visible: dict[str, Any], *, external: bool = False,
    tokens: list[str] | tuple[str, ...] = (),
) -> dict[str, dict[str, Any]]:  # fmt: skip
    """The prompt variables of both reviewers (``methods`` / ``citations``). ``tokens``: the authors'
    personal data (:func:`author_tokens`): every line of every block that carries it reads
    :data:`~orange_core.papers.review.AUTHOR_BLOCK` (the visible text is redacted already, line by line)."""
    text = fence(visible.get("numbered"), limit=TEXT_LIMIT)
    if visible.get("truncated"):
        text += "\n[the text is cut here: the rest of the paper is not shown]"
    paper = _paper_block(st, external=external)
    sections = _sections_list(st)
    out = {
        "methods": {
            "paper": paper, "sections": sections, "text": text, "values": _values_block(inputs),
            "raw": _raw_block(inputs), "claims": _claims_block(inputs), "rigor": _rigor_block(inputs),
        },
        "citations": {
            "paper": paper, "sections": sections, "text": text, "citations": _citations_block(inputs),
            "findings": _findings_block(inputs),
        },
    }  # fmt: skip
    for group in out.values():
        for key, value in group.items():
            if key != "text" and isinstance(value, str):
                group[key] = rv.redact_personal(value, tokens)
    return out


def _r_reviewer_vars(s: ExploreServices, st: dict[str, Any], inputs: dict[str, Any], visible: dict[str, Any]) -> dict[str, Any]:
    """The reviewers' prompt variables with the authors' personal data removed from every block built
    from the paper's sources: the citing sentences, the claims, the ledger's names, the title."""
    toml = _papers(s).read_toml(st["paper_id"], sync=False)
    return reviewer_vars(st, inputs, visible, tokens=author_tokens(toml))


def _excerpts(lines: Sequence[Sequence[Any]], reviews: Sequence[rp.PanelReview]) -> str:  # i18n: allow — prompt input (English by design, plan §5.13)
    """The lines of the redacted visible text around every ``line:`` reference of the reviewers' items
    (numbered like the reviewers' text; overlapping ranges joined; at most :data:`EXCERPT_LINES` lines
    per item and :data:`EXCERPT_LIMIT` characters in all)."""
    shown: set[int] = set()
    used = 0
    for item in (i for review in reviews for i in review.items):
        mine: list[int] = []
        for ref in item.evidence:
            m = re.fullmatch(r"line:(\d+)(?:-(\d+))?", ref)
            if m is None:
                continue
            lo, hi = int(m.group(1)), int(m.group(2) or m.group(1))
            mine += range(max(1, lo - EXCERPT_CONTEXT), min(len(lines), hi + EXCERPT_CONTEXT) + 1)
        for number in list(dict.fromkeys(mine))[:EXCERPT_LINES]:
            if number in shown:
                continue
            size = len(f"L{number}| {lines[number - 1][1]}") + 1
            if used + size > EXCERPT_LIMIT:
                break
            shown.add(number)
            used += size
    out: list[str] = []
    before = 0
    for number in sorted(shown):
        if before and number != before + 1:
            out.append("…")
        out.append(f"L{number}| {lines[number - 1][1]}")
        before = number
    return "\n".join(out)


def _r_chair_vars(  # i18n: allow — prompt input (English by design, plan §5.13)
    s: ExploreServices, st: dict[str, Any], inputs: dict[str, Any], visible: dict[str, Any],
    results: list[dict[str, Any]],
) -> dict[str, Any] | None:  # fmt: skip
    """The area chair's prompt variables, built from the reviewers' *settled* items (``None``: nothing
    to merge, no call). The reviewers are numbers only: no model, provider or family; the authors'
    personal data is removed as in the reviewers' blocks."""
    reviews = rp.settle_reviews(results, _context(st, inputs, visible))
    if not rp.needs_chair(reviews):
        return None
    tokens = author_tokens(_papers(s).read_toml(st["paper_id"], sync=False))

    def safe(value: Any, limit: int = 1500) -> str:
        return rv.redact_personal(fence(value, limit=limit), tokens)

    out: list[str] = []
    for review in reviews:
        if review.status != "ok":
            out.append(f"Reviewer {review.number}: no answer (the call failed)")
            continue
        out.append(f"Reviewer {review.number}: {len(review.items)} items")
        if review.summary:
            out.append(f"Summary: {safe(review.summary)}")
        for item in review.items:
            parts = [f"- {item.id} [{item.severity}]" + (f" section {item.section}" if item.section else "")]
            if item.quote:
                parts.append(f'quote: "{safe(item.quote, 500)}"')
            parts.append(f"issue: {safe(item.issue)}")
            parts.append(f"required change: {safe(item.required_change)}")
            if item.evidence:
                parts.append("evidence: " + ", ".join(safe(e, 120) for e in item.evidence))
            if item.downgraded:
                parts.append(f"lowered by Orange from {item.proposed_severity}: {item.downgraded}")
            out.append(" | ".join(parts))
    excerpts = _excerpts(visible.get("lines") or [], reviews)
    return {
        "paper": rv.redact_personal(_paper_block(st), tokens),
        "sections": rv.redact_personal(_sections_list(st), tokens),
        "reviews": "\n".join(out),
        "excerpts": fence(excerpts, limit=EXCERPT_LIMIT, empty="none"),
    }


def _r_revise_vars(
    s: ExploreServices, st: dict[str, Any], name: str, items: list[dict[str, Any]], evidence: dict[str, Any],
    existing: str,
) -> dict[str, Any]:  # fmt: skip
    """The reviser's prompt variables, the authors' personal data removed from every block. A section
    whose own body carries it is not revised (``personal``: the body cannot be shown redacted, the
    revision would replace it): it is listed for the authors."""
    tokens = author_tokens(_papers(s).read_toml(st["paper_id"], sync=False))
    lines = existing.split("\n")
    # as written and reduced to its words (``Ada~Lovelace``, ``Ada \\textsc{Lovelace}``)
    if tokens and (rv.personal_lines(lines, tokens) or rv.personal_lines([_plain(x) for x in lines], tokens)):
        return {"personal": True, "vars": None}
    blocks = {
        "paper": _paper_block(st),
        "evidence": _evidence_block(evidence),
        "references": _references_block(evidence),
        "figures": _figures_block(st),
        "items": _items_block(items),
    }
    out: dict[str, Any] = {key: rv.redact_personal(value, tokens) for key, value in blocks.items()}
    out["section"] = name
    out["current"] = fence(existing, limit=REVISE_LIMIT, empty="(empty)")
    return {"personal": False, "vars": out}


def _items_block(items: list[dict[str, Any]]) -> str:  # i18n: allow — prompt input (English by design, plan §5.13)
    out = []
    for i in items:
        parts = [f"- {i['id']} [{i['severity']}]"]
        if i.get("quote"):
            parts.append(f'quote: "{fence(i["quote"], limit=500)}"')
        parts.append(f"issue: {fence(i.get('issue'), limit=1500)}")
        parts.append(f"required change: {fence(i.get('required_change'), limit=1500)}")
        if i.get("evidence"):
            parts.append("evidence: " + ", ".join(fence(e, limit=120) for e in i["evidence"]))
        for other in (i.get("raised") or [])[1:]:  # the review panel: the other reviewers' wording
            parts.append(
                f"also raised by another reviewer: issue: {fence(other.get('issue'), limit=1500)} | "
                f"required change: {fence(other.get('required_change'), limit=1500)}"
            )
        out.append(" | ".join(parts))
    return "\n".join(out)


# ============================================================================================
# run context and phases
# ============================================================================================


@dataclass
class _RAcc(_Acc):
    rounds: list[dict[str, Any]] = field(default_factory=list)
    revisions: list[dict[str, Any]] = field(default_factory=list)
    round_index: int = 0
    stop: str | None = None
    hidden: list[dict[str, Any]] = field(default_factory=list)


class _ReviewRun(_WriteRun):
    def __init__(self, ctx: JobContext, s: ExploreServices, params: ReviewParams) -> None:
        self.ctx = ctx
        self.s = s
        self.params = params  # type: ignore[assignment]
        self.job_id = params.job_id
        self.attempt = 0
        self.has_job = False
        self.acc = _RAcc()

    async def start(self) -> dict[str, Any]:
        from orange_core.explore.pipelines import _start_job

        info = await self.step("review:start", _start_job, self.s, self.job_id)
        self.attempt = int(info["attempt"])
        self.has_job = bool(info["has_job"])
        return info

    async def progress(
        self, name: str, phase: str, *, agents: Any = (), verdict: str = "continue"
    ) -> None:
        if not self.has_job:
            return
        acc: _RAcc = self.acc  # type: ignore[assignment]
        last = acc.rounds[-1] if acc.rounds else {}
        data = {
            "round": acc.round_index,
            "max_rounds": int(acc.settings.get("rounds") or 0),
            "phase": phase,
            "agents": list(agents),
            "paper_id": acc.settings.get("paper_id") or self.params.paper_id,
            "review_round": last.get("round"),
            "open_blockers": len(last.get("open_blockers") or []),
            "verdict": verdict,
        }
        await self.step(
            f"{name}:progress:{phase}", _write_progress, self.s, self.job_id, data,
            self.idem(name, "progress", phase),
        )  # fmt: skip

    async def llm(
        self, name: str, role: str, prompt_id: str, vars: dict[str, Any], output: type[BaseModel],
        model: str | None = None, record: tuple[int, str] | None = None,
    ) -> dict[str, Any]:  # fmt: skip
        rule = (self.acc.settings.get("family_rule") or {}).get(role)
        spec = LlmSpec(
            role=role, prompt_id=prompt_id, vars=vars, output_type=output, stage="review",
            idem=self.idem(name), job_id=self.job_id, language=self._language_for(role),
            # a reviewer is never served by the writers' families (nor, then, by a family Orange does not
            # know); with nothing to compare (no writer, no AI-written text) there is no rule
            avoid_families=tuple(rule) if rule else None,
            model_override=model,  # one member of the review panel
        )  # fmt: skip
        if record is None:
            return await self.step(name, _llm_step, self.s, spec)
        # a call of review round ``record[0]`` by reviewer ``record[1]``: it goes into the AI-use ledger
        paper_id = self.acc.settings["paper_id"]
        return await self.step(name, _r_llm, self.s, spec, paper_id, *record)

    def _language_for(self, role: str) -> str:
        # the paper's language for every role: revised text goes into the paper, and the reviewers'
        # quotes must be the paper's own words (Orange's own messages use the agent language)
        return self.language


async def _ensure_build(run: _ReviewRun, evidence: dict[str, Any], tag: str) -> dict[str, Any]:
    s, st, acc = run.s, run.acc.settings, run.acc
    current = await run.step(f"{tag}:current", _r_build_current, s, st)
    if current["current"]:
        return {"ok": True, "reused": True}
    if st.get("revise_blocked") is None:
        before = len(acc.builds)
        await _build_phase(run, evidence, f"{tag}:", check_policy=False)
        return acc.builds[-1] if len(acc.builds) > before else {"ok": False}
    await run.control(f"{tag}:build:control")
    await run.progress(f"{tag}:build", "building", agents=[run.agent("latex_fixer", "building", round=1)])
    build = await run.step(f"{tag}:build", _w_build, s, st, run.idem(tag, "build"))
    acc.builds.append(build)
    return build


async def _review_round(
    run: _ReviewRun, k: int, rounds_done: int, carried: dict[str, Any] | None = None
) -> dict[str, Any]:
    s, st, acc = run.s, run.acc.settings, run.acc
    tag = f"r{k}"
    await run.control(f"{tag}:visible:control")
    await run.progress(f"{tag}:visible", "extracting", agents=[run.agent("orchestrator", "extracting_text")])
    visible = await run.step(f"{tag}:visible", _r_visible, s, st)
    inputs = await run.step(f"{tag}:inputs", _r_inputs, s, st, visible)
    begun = await run.step(f"{tag}:begin", _r_begin, s, st, run.job_id, rounds_done, run.idem(tag, "begin"))
    round_no = int(begun["round"])
    variables = await run.step(f"{tag}:vars", _r_reviewer_vars, s, st, inputs, visible)
    panel: list[str] = list(st.get("panel") or [])  # a step of an older job has no such key
    methods = None
    results: list[dict[str, Any]] = []
    if panel:
        await run.progress(f"{tag}:panel", "reviewing",
                           agents=[run.agent("review_panel", "reviewing_panel", round=round_no, models=len(panel))])  # fmt: skip
        results = await _gather(
            [
                run.llm(f"{tag}:panel:{n}", "review_panel", "methods_reviewer.review", variables["methods"],
                        MethodsReviewDraft, model=ref, record=(round_no, f"methods_{n}"))
                for n, ref in enumerate(panel, start=1)
            ]
        )  # fmt: skip
    else:
        await run.progress(f"{tag}:methods", "reviewing",
                           agents=[run.agent("methods_reviewer", "reviewing_methods", round=round_no)])  # fmt: skip
        methods = await run.llm(f"{tag}:methods", "methods_reviewer", "methods_reviewer.review",
                                variables["methods"], MethodsReviewDraft, record=(round_no, "methods"))  # fmt: skip
    await run.progress(f"{tag}:citations", "reviewing",
                       agents=[run.agent("citation_reviewer", "reviewing_citations", round=round_no)])  # fmt: skip
    citations = await run.llm(f"{tag}:citations", "citation_reviewer", "citation_reviewer.review",
                              variables["citations"], CitationReviewDraft,
                              record=(round_no, "citations"))  # fmt: skip
    merged: list[Any] = []
    if panel:
        chair = None
        chair_vars = await run.step(f"{tag}:chair:vars", _r_chair_vars, s, st, inputs, visible, results)
        if chair_vars is not None:
            await run.progress(f"{tag}:chair", "reviewing",
                               agents=[run.agent("area_chair", "merging_reviews", round=round_no)])  # fmt: skip
            chair = await run.llm(f"{tag}:chair", "area_chair", "area_chair.merge", chair_vars, AreaChairDraft,
                                  record=(round_no, "area_chair"))  # fmt: skip
        merged = [results, chair]
    if carried:
        merged = [*merged, carried] if panel else [None, None, carried]
    created = (await run.ctx.now()).isoformat()
    recorded = await run.step(
        f"{tag}:record", _r_record, s, st, run.job_id, round_no, visible, inputs, methods, citations, created,
        run.idem(tag, "record"), *merged,
    )  # fmt: skip
    acc.hidden.append({"round": round_no, **{k2: visible["report"].get(k2) for k2 in ("pieces", "characters", "pages_affected")}})
    return recorded


async def _revise_phase(run: _ReviewRun, last: dict[str, Any], evidence: dict[str, Any]) -> list[dict[str, Any]]:
    s, st, acc = run.s, run.acc.settings, run.acc
    round_no = int(last["round"])
    names = [n for n, _h in st["sections"]]
    by_section: dict[str, list[dict[str, Any]]] = {}
    unassigned = []
    for item in last.get("items") or []:
        # the reviewers' items go to their section; Orange's own findings (a hand-typed number, a
        # missing reference, hidden text) need the authors and are listed for them
        # a disputed blocker is the user's to settle: it is not revised
        if item.get("origin") != "check" and item.get("ac") != "disputed" and item.get("section") in names:
            by_section.setdefault(item["section"], []).append(item)
        else:
            unassigned.append(item["id"])
    results = []
    # an interrupted attempt of this job may have revised some sections already: their results stand
    before = await run.step(f"v{round_no}:before", _r_revised_before, s, st, run.job_id, round_no)
    for name in [n for n in names if n in by_section]:
        if name in before:
            results.append(before[name])
            continue
        tag = f"v{round_no}:{name}"
        await run.control(f"{tag}:control")
        heading = dict((n, h) for n, h in st["sections"]).get(name, name)
        await run.progress(tag, "revising", agents=[run.agent("section_writer", "revising_section", section=heading)])
        current = await run.step(f"{tag}:input", _r_revise_input, s, st, name)
        res: dict[str, Any]
        if current.get("blocked"):
            res = {"error": {"code": current["blocked"], "message": "venue policy prohibits revising"}}
        elif current.get("too_long"):  # shown cut, the revision would lose the rest of the section
            res = {"error": {"code": "too_long", "message": "the section is too long to revise"}}
        else:
            prompt = await run.step(
                f"{tag}:vars", _r_revise_vars, s, st, name, by_section[name], evidence, current["existing"]
            )
            if prompt["personal"]:  # the authors' personal data never goes to a model
                res = {"error": {"code": "personal_data", "message": "the section carries the authors' personal data"}}
            else:
                res = await run.llm(f"{tag}:revise", "section_writer", "section_writer.revise", prompt["vars"],
                                    SectionRevision)  # fmt: skip
        saved = await run.step(
            f"{tag}:save", _r_save_revision, s, st, name, by_section[name], res, current, run.job_id, round_no,
            run.idem(tag, "save"),
        )  # fmt: skip
        results.append(saved)
    await run.step(f"v{round_no}:response", _r_write_response, s, st, run.job_id, round_no, results, unassigned)
    acc.revisions.append({"round": round_no, "sections": results, "unassigned": unassigned})
    await run.control(f"v{round_no}:checks:control")
    await run.progress(f"v{round_no}:checks", "checking", agents=[run.agent("orchestrator", "checking")])
    acc.checks = await run.step(f"v{round_no}:checks", _w_checks, s, st)
    return results


def _actionable(last: dict[str, Any]) -> int:
    """Blocker and major items of the reviewers (Orange's own findings need the authors: a revision
    cannot add a ledger value or a verified reference)."""
    return sum(
        1
        for i in last.get("items") or []
        if i.get("origin") != "check" and i.get("ac") != "disputed" and i.get("severity") in ("blocker", "major")
    )


def _next(last: dict[str, Any], done: int, st: dict[str, Any]) -> str:
    """What follows a finished round: ``reviewer_failed`` (a reviewer's call failed: the round is no
    complete self-check, never ``clean``), ``clean`` (no blocker or major item of the reviewers left),
    ``disputed`` (only disputed blockers of the review panel left: the user settles them),
    ``rounds_exhausted``, ``revise_off`` / ``ai_text_prohibited`` (no revision allowed) or ``revise``."""
    if last.get("unreadable"):
        return "round_unreadable"
    if last.get("failed_reviewers"):
        return "reviewer_failed"
    if not _actionable(last):
        disputed = last.get("disputed", [i for i in last.get("items") or [] if i.get("ac") == "disputed"])
        return "disputed" if disputed else "clean"
    if done >= int(st["rounds"]):
        return "rounds_exhausted"
    if st.get("revise_blocked"):
        return "revise_" + str(st["revise_blocked"]) if st["revise_blocked"] == "off" else str(st["revise_blocked"])
    names = {n for n, _h in st.get("sections") or []}
    if not any(
        i.get("origin") != "check" and i.get("ac") != "disputed" and i.get("section") in names
        for i in last.get("items") or []
    ):
        return "nothing_to_revise"  # no item names a section: a revision could change nothing
    return "revise"


def _payload(run: _ReviewRun, outcome: str, reason: str | None, finished: str) -> dict[str, Any]:
    acc: _RAcc = run.acc  # type: ignore[assignment]
    return {
        "outcome": outcome,
        "reason": reason,
        "started_at": acc.started_at,
        "finished_at": finished,
        "rounds": [{k: v for k, v in r.items() if k != "items"} for r in acc.rounds],
        "revisions": acc.revisions,
        "builds": acc.builds,
        "fixes": acc.fixes,
        "checks": acc.checks,
        "hidden": acc.hidden,
    }


async def _report(run: _ReviewRun, outcome: str, reason: str | None) -> str:
    finished = (await run.ctx.now()).isoformat()
    return await run.step(
        f"review:report:{outcome}", _r_report, run.s, run.acc.settings, run.job_id,
        _payload(run, outcome, reason, finished), run.idem("report", outcome),
    )  # fmt: skip


def _result(run: _ReviewRun, outcome: str, reason: str | None, report: str | None = None) -> ReviewResult:
    acc: _RAcc = run.acc  # type: ignore[assignment]
    last = acc.rounds[-1] if acc.rounds else {}
    return ReviewResult(
        job_id=run.job_id,
        outcome=outcome,
        reason=reason,
        paper_id=acc.settings.get("paper_id") or run.params.paper_id,
        rounds=[int(r["round"]) for r in acc.rounds],
        open_blockers=list(last.get("open_blockers") or []),
        report_path=report,
        summary={
            "attempt": run.attempt,
            "revisions": len(acc.revisions),
            "builds": len(acc.builds),
            "failing_gates": [g.get("gate") for g in acc.checks.get("gates") or []],
            "counts": {k: last.get(k) for k in ("blockers", "majors", "minors")} if last else {},
        },
    )


async def _body(run: _ReviewRun) -> ReviewResult:
    s, acc = run.s, run.acc
    racc: _RAcc = acc  # type: ignore[assignment]
    start = await run.start()
    if start.get("terminal"):
        return _result(run, start["terminal"] if start["terminal"] != "completed" else "done", "already_finished")
    st = await run.step("review:settings", _r_settings, s, run.params, run.job_id)
    acc.settings = st
    acc.started_at = (await run.ctx.now()).isoformat()
    await run.progress("review", "starting", agents=[run.agent("orchestrator", "review_starting")])
    await run.control("review:control")
    evidence = await run.step("review:evidence", _w_evidence, s, st["paper_id"])
    earlier = await run.step("review:earlier", _r_job_rounds, s, st, run.job_id)
    done = int(earlier["done"])
    last = earlier["last"]
    racc.round_index = done
    if last is not None:
        # the earlier rounds as recorded; the last one is the object the loop goes on with
        racc.rounds.extend([*earlier.get("summaries", [])[:-1], last])
    reason = None
    while True:
        if last is not None:
            decision = _next(last, done, st)
            if decision != "revise":
                reason = decision
                break
            if not last.get("revised"):
                revised = await _revise_phase(run, last, evidence)
                last["revised"] = True
                if not any(r.get("status") == "revised" for r in revised):
                    blocked = next((r.get("blocked") for r in revised if r.get("blocked")), None)
                    reason = str(blocked) if blocked else "revision_unchanged"
                    break
            evidence = await run.step(f"review:evidence:{done}", _w_evidence, s, st["paper_id"])
        build = await _ensure_build(run, evidence, f"b{done}")
        if not build.get("ok"):
            reason = "no_tex" if build.get("no_tex") else "build_failed"
            break
        # a disputed blocker stays until the user settles it, also when this round does not raise it
        disputed = [i for i in last.get("items") or [] if i.get("ac") == "disputed"] if last else []
        carried = {"round": last["round"], "items": disputed} if disputed else None
        last = await _review_round(run, done, done, carried)
        done += 1
        racc.round_index = done
        racc.rounds.append(last)
    await run.control("checks:control")
    await run.progress("checks", "checking", agents=[run.agent("orchestrator", "checking")])
    acc.checks = await run.step("review:checks", _w_checks, s, st)
    await run.progress("review", "reporting", agents=[run.agent("orchestrator", "review_reporting")])
    path = await _report(run, "done", reason)
    await run.progress("review", "done", verdict="done")
    await run.set_state("review:completed", JobState.COMPLETED, reason)
    return _result(run, "done", reason, path)


def report_stopped_review_job(s: ExploreServices, job_id: str, *, outcome: str = "cancelled") -> str | None:
    """Report and final ``job.progress`` of a review job the server stopped outside its pipeline (a
    paused job that is cancelled): an open round of the job is closed as aborted, the report lists the
    rounds the job finished (from the events). Not for workflows (reads the clock)."""
    from orange_core.clock import utcnow

    job = s.jobs.get(job_id)
    params = dict(job.params or {})
    papers = _papers(s)
    try:
        paper = papers.get(str(params.get("paper_id") or ""))
        toml = papers.read_toml(paper.id, sync=False)
    except OrangeError:
        return None
    _r_abort(s, paper.id, job_id, f"{job_id}:stopped:abort")
    lang = toml.paper_language
    st = {
        "paper_id": paper.id,
        "dir": paper.dir,
        "title": toml.title,
        "locale": s.workspace.config.locale.agent_language,
        "sections": [[n, section_title(n, lang)] for n in [*toml.sections, *toml.appendix]],
        "rounds": int(params.get("rounds") or toml.review.max_rounds),
    }
    earlier = _r_job_rounds(s, st, job_id)
    rounds = earlier["summaries"]
    payload = {"outcome": outcome, "reason": "user", "finished_at": utcnow().isoformat(), "rounds": rounds}
    rel = _r_report(s, st, job_id, payload, f"{job_id}:stopped:report:{outcome}")
    progress = {**(job.progress or {}), "phase": "done", "agents": [], "verdict": "done"}
    _write_progress(s, job_id, progress, f"{job_id}:stopped:progress:{outcome}")
    return rel


async def review_pipeline(ctx: JobContext, services: ExploreServices, params: ReviewParams) -> ReviewResult:
    """The review job of ``params.paper_id`` (see the module docstring)."""
    run = _ReviewRun(ctx, services.for_task(params.models), params)

    async def close_round(name: str) -> None:
        if run.has_job and run.acc.settings:
            await run.step(name, _r_abort, run.s, run.acc.settings["paper_id"], run.job_id, run.idem(name))

    try:
        return await _body(run)
    except JobCancelled:
        if run.has_job:
            await close_round("review:cancelled:abort")
            path = await _report(run, "cancelled", "user") if run.acc.settings else None
            await run.progress("review:cancelled", "done", verdict="done")
            await run.step("review:cancelled", _cancel_job, run.s, run.job_id, run.idem("cancelled"))
            return _result(run, "cancelled", "user", path)
        return _result(run, "cancelled", "user")
    except (JobPaused, BudgetExceeded) as exc:
        reason = "budget" if isinstance(exc, BudgetExceeded) else "user"
        await close_round("review:paused:abort")
        await run.progress("review:paused", "paused", verdict="paused")
        await run.set_state("review:paused", JobState.PAUSED, reason)
        return _result(run, "paused", reason)
    except OrangeError as exc:
        log.warning("review job %s failed: %s (%s)", run.job_id, exc.code, exc.message)
        await close_round("review:failed:abort")
        await run.set_state("review:failed", JobState.FAILED, exc.code, exc.message[:500])
        return _result(run, "failed", exc.code)
