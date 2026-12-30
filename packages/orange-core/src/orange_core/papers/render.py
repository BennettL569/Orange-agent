"""Localized Markdown files of a writing package: ``README.md``, ``outline.md``, the point cards and
the venue requirements. Pure functions of their inputs (no clock, no I/O), so a package built twice
from the same state has byte-identical files.

Text comes from the ``papers`` catalog (and the point labels of the ``points`` catalog) in the
project's agent language; card text written by the user or an agent is copied as written.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from orange_core.i18n import t
from orange_core.points.model import ResearchPoint, dispute_key
from orange_core.points.views import conclusion_text, review_lines, status_text
from orange_core.questions.model import Assumption, Question
from orange_core.shared_types import PRE_DIMENSIONS, Dimension, RigorItem
from orange_core.venues.schema import LocalizedText, VenueProfile

__all__ = [
    "CardContext",
    "PointNotes",
    "render_card",
    "render_outline",
    "render_readme",
    "render_venue",
]


@dataclass
class PointNotes:
    """What the package knows about a point besides its card."""

    questions: list[Question] = field(default_factory=list)
    """Open questions about the point (blocking first)."""
    assumptions: list[Assumption] = field(default_factory=list)
    runs: list[str] = field(default_factory=list)
    """Linked runs included in the package."""
    references: list[str] = field(default_factory=list)
    """Citekeys of included references the point names."""
    uncitable: list[str] = field(default_factory=list)
    """Works the point names that may not be cited (retracted, unverified, not in the library)."""
    retraction_unknown: list[str] = field(default_factory=list)
    """Citekeys of :attr:`references` whose retraction status is unknown."""
    concerns: list[str] = field(default_factory=list)
    """Citekeys of :attr:`references` with an expression of concern."""


@dataclass
class CardContext:
    locale: str
    venue_id: str | None = None


class _T:
    def __init__(self, locale: str) -> None:
        self.locale = locale

    def __call__(self, message_key: str, /, **args: Any) -> str:
        return t(message_key, self.locale, **args)

    def text(self, value: LocalizedText | None) -> str:
        if value is None:
            return ""
        if self.locale.startswith("zh") and value.zh:
            return value.zh
        return value.en

    def sep(self) -> str:
        return t("points.view.list_separator", self.locale)

    def meta(self, label: str, value: Any) -> str:
        return t("points.view.meta_line", self.locale, label=label, value=str(value))


def _clean(text: str | None) -> str:
    if not text:
        return ""
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    return "\n".join(lines).strip()


def _cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def _num(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:.2f}".rstrip("0").rstrip(".") if value % 1 else str(int(value))


def _join(lines: Iterable[str]) -> str:
    return "\n".join(lines).rstrip() + "\n"


def _bullets(items: Iterable[str], empty: str) -> list[str]:
    out = [f"- {item}" for item in items]
    return out or [f"- {empty}"]


# ============================================================================================
# point card
# ============================================================================================


def render_card(point: ResearchPoint, notes: PointNotes, ctx: CardContext) -> str:
    """``points/<id>/card.md``."""
    r = _T(ctx.locale)
    out = [f"# {r('papers.card.title', id=point.id, title=' '.join(_clean(point.title).split()))}", ""]
    meta = [
        r.meta(r("points.view.label.status"), status_text(point, ctx.locale)),
        r.meta(r("papers.card.label.revision"), point.revision),
    ]
    conclusion = conclusion_text(point, ctx.locale)
    if conclusion:
        meta.append(r.meta(r("points.view.label.conclusion"), conclusion))
    if point.primary_venue:
        meta.append(r.meta(r("points.view.label.primary_venue"), point.primary_venue))
    out += [*meta, ""]

    for name in ("problem", "hypothesis", "motivation", "method", "claimed_delta"):
        value = _clean(getattr(point, name))
        out += [f"## {r(f'points.view.heading.{name}')}", "", value or r("points.view.none"), ""]

    datasets = list(point.resources.datasets)
    if point.user_inputs is not None and point.user_inputs.dataset and point.user_inputs.dataset not in datasets:
        datasets.append(point.user_inputs.dataset)
    out += [f"## {r('papers.card.heading.datasets')}", ""]
    out += _bullets((_cell(d) for d in datasets), r("points.view.none"))
    out.append("")

    v = point.validation
    out += [f"## {r('points.view.heading.validation')}", ""]
    out.append(r.meta(r("points.view.label.validation_kind"), r(f"points.validation_kind.{v.kind.value}")))
    for key, value in (
        ("mve_plan", v.mve_plan),
        ("success_threshold", v.success_threshold),
        ("kill_criteria", v.kill_criteria),
        ("upgrade_experiment", v.upgrade_experiment),
    ):
        if value:
            out.append(r.meta(r(f"points.view.label.{key}"), _cell(value)))
    out.append("")

    out += _scores(r, point)
    out += _closest_work(r, point)
    out += _verification(r, point)
    out += _venues(r, point, ctx.venue_id)
    out += _critique(r, point)

    out += [f"## {r('papers.card.heading.questions')}", ""]
    out += _bullets(
        (_question_line(r, q) for q in notes.questions), r("papers.card.no_questions")
    )
    out.append("")
    if notes.assumptions:
        out += [f"## {r('papers.card.heading.assumptions')}", ""]
        out += [f"- {_assumption_line(r, a)}" for a in notes.assumptions]
        out.append("")

    out += [f"## {r('papers.card.heading.evidence')}", ""]
    out.append(r.meta(r("papers.card.label.runs"), r.sep().join(notes.runs) or r("points.view.none")))
    out.append(
        r.meta(
            r("papers.card.label.references"),
            r.sep().join(f"[@{k}]" for k in notes.references) or r("points.view.none"),
        )
    )
    if notes.retraction_unknown:
        out.append(
            r.meta(r("papers.card.label.retraction_unknown"), r.sep().join(f"[@{k}]" for k in notes.retraction_unknown))
        )
    if notes.concerns:
        out.append(r.meta(r("papers.card.label.concern"), r.sep().join(f"[@{k}]" for k in notes.concerns)))
    if notes.uncitable:
        out.append(r.meta(r("papers.card.label.uncitable"), r.sep().join(f"`{k}`" for k in notes.uncitable)))
    prov = point.provenance
    if prov.models:
        out.append(r.meta(r("points.view.label.models"), r.sep().join(f"`{_cell(m)}`" for m in prov.models)))
    if prov.prompts:
        out.append(r.meta(r("points.view.label.prompts"), r.sep().join(f"`{_cell(p)}`" for p in prov.prompts)))
    return _join(out)


def _scores(r: _T, point: ResearchPoint) -> list[str]:
    out = [f"## {r('points.view.heading.scores')}", ""]
    if not point.scores:
        return [*out, r("points.view.no_scores"), ""]
    for dim in (*PRE_DIMENSIONS, Dimension.E):
        score = point.scores.get(dim)
        if score is None:
            continue
        flag = f" ⚠ {r('points.view.needs_review')}" if score.needs_human_review else ""
        out.append(
            f"### {r('papers.card.score_heading', dimension=r(f'points.dimension.{dim.value}'), value=_num(score.value), spread=_num(score.disagreement))}{flag}"
        )
        out.append("")
        for judge in score.judges:
            out.append(
                "- "
                + r(
                    "papers.card.judge_line",
                    model=judge.model,
                    family=judge.family,
                    value=_num(judge.value),
                    rationale=_cell(judge.rationale) or r("papers.card.no_rationale"),
                )
            )
        if score.evidence:
            out.append(r.meta(r("papers.card.label.score_evidence"), r.sep().join(_cell(e) for e in score.evidence)))
        out.append("")
    return out


def _closest_work(r: _T, point: ResearchPoint) -> list[str]:
    out = [f"## {r('points.view.heading.closest_work')}", ""]
    if not point.closest_work:
        return [*out, r("points.view.none"), ""]
    for work in point.closest_work:
        verified = r("points.view.yes") if work.verified else r("points.view.no")
        line = r(
            "papers.card.work_line",
            title=_cell(work.title),
            key=work.key,
            year=str(work.year or "—"),
            verified=verified,
        )
        out.append(f"- {line}")
        for axis, diff in sorted(work.differences.items()):
            out.append(f"  - {_cell(axis)}: {_cell(diff)}")
    return [*out, ""]


def _verification(r: _T, point: ResearchPoint) -> list[str]:
    out = [f"## {r('papers.card.heading.verification')}", ""]
    if point.evidence_type is not None:
        out.append(r.meta(r("papers.card.label.evidence_type"), r(f"points.evidence_type.{point.evidence_type.value}")))
    if point.reasoning_check is not None:
        out += ["", *review_lines(r.locale, point, level=3)]
    elif point.reasoning_reviews:
        for review in point.reasoning_reviews:
            verdict = r("points.view.rigor_pass") if review.passed else r("points.view.rigor_fail")
            out.append(
                "- "
                + r(
                    "papers.card.review_line",
                    model=review.model,
                    family=review.family,
                    verdict=verdict,
                    rationale=_cell(review.rationale) or r("papers.card.no_rationale"),
                )
            )
    else:
        out.append(f"- {r('papers.card.no_reviews')}")
    out += ["", f"### {r('points.view.heading.rigor')}", ""]
    for item in RigorItem:
        value = point.rigor.get(item)
        state = (
            r("points.view.rigor_pass")
            if value is True
            else r("points.view.rigor_fail")
            if value is False
            else r("points.view.rigor_unknown")
        )
        out.append(f"- {r(f'points.rigor.{item.value}')}: {state}")
    return [*out, ""]


def _venues(r: _T, point: ResearchPoint, venue_id: str | None) -> list[str]:
    out = [f"## {r('papers.card.heading.venues')}", ""]
    if not point.venue_fit:
        return [*out, r("points.view.no_verdicts"), ""]
    for v in point.venue_fit:
        mark = " ★" if venue_id and v.target_id == venue_id else ""
        out.append(
            f"### {_cell(v.target_id)}{mark}: {r(f'points.verdict.{v.level.value}')} "
            f"({r('papers.card.confidence', confidence=r(f'points.confidence.{v.confidence.value}'))})"
        )
        out.append("")
        if v.target_id in point.outdated_verdicts:
            why = "_profile" if point.outdated_reasons.get(v.target_id) == "profile_changed" else ""
            out += [f"> {r(f'points.view.verdict_outdated{why}')}", ""]
        from orange_core.venues.record_text import profile_line

        own_line = profile_line(v, r.locale)
        if own_line:
            out += [f"_{_cell(own_line)}_", ""]
        if v.gaps:
            out.append(r("points.view.label_line", label=r("points.view.label.gaps")))
            out += [f"- {_cell(g)}" for g in v.gaps]
        if v.rationale:
            out.append(r.meta(r("points.view.label.rationale"), _cell(v.rationale)))
        out.append("")
    out += [r("points.view.no_probability"), ""]
    return out


def _critique(r: _T, point: ResearchPoint) -> list[str]:
    out = [f"## {r('papers.card.heading.critique')}", ""]
    items: list[str] = []
    if point.refuted_by is not None:
        items.append(r("points.view.refuted_by", work=f"{point.refuted_by.title} ({point.refuted_by.key})"))
    if point.ethics_block:
        items.append(r("points.view.ethics_block", reason=point.ethics_block))
    if point.flags.stale:
        reasons = r.sep().join(_stale_reason(r, code) for code in point.flags.stale_reasons)
        items.append(r("points.view.stale", reasons=reasons or "—"))
    items += [_cell(risk) for risk in point.risks]
    if point.reasoning_check:
        for defect in point.reasoning_check.defects:
            if defect.state != "todo" or not defect.done:
                group = r(f"points.review.group.{defect.state}")
                items.append(f"{group} — {_cell(defect.id)} {_cell(defect.statement)}")
    for dim in (*PRE_DIMENSIONS, Dimension.E):
        score = point.scores.get(dim)
        if score is not None and score.needs_human_review:
            items.append(
                r(
                    "papers.card.disagreement",
                    dimension=r(f"points.dimension.{dim.value}"),
                    spread=_num(score.disagreement),
                )
            )
    out += _bullets(items, r("points.view.none"))
    return [*out, ""]


def _stale_reason(r: _T, code: str) -> str:
    key = f"points.stale_reason.{code}"
    text = r(key)
    return code if text == key else text


def _question_line(r: _T, q: Question) -> str:
    text = r("papers.question_line", id=q.id, text=_cell(q.text))
    return f"{text} ({r('papers.blocking')})" if q.blocking else text


def _assumption_line(r: _T, a: Assumption) -> str:
    return r(
        "papers.assumption_line",
        id=a.id,
        text=_cell(a.text),
        basis=f"{r(f'papers.basis.{a.basis.kind.value}')} `{_cell(a.basis.ref)}`",
    )


# ============================================================================================
# README
# ============================================================================================


def render_readme(
    *,
    locale: str,
    points: Sequence[ResearchPoint],
    notes: Mapping[str, PointNotes],
    verified: Mapping[str, bool],
    warnings: Sequence[Mapping[str, Any]],
    venue_name: str | None,
    references: int,
    excluded_references: int,
    runs: int,
    excluded_runs: int,
    orange_version: str,
    pack_format: str,
    pack_version: int,
    paper_type: str,
) -> str:
    r = _T(locale)
    if len(points) == 1:
        title = r("papers.readme.title_one", title=" ".join(_clean(points[0].title).split()))
    else:
        title = r("papers.readme.title_many", count=len(points))
    out = [f"# {title}", "", r("papers.readme.generated", version=orange_version, format=pack_format, pack_version=pack_version), ""]
    out.append(r.meta(r("papers.readme.label.points"), r.sep().join(p.id for p in points)))
    out.append(r.meta(r("papers.readme.label.paper_type"), r(f"papers.paper_type.{paper_type}")))
    out.append(r.meta(r("papers.readme.label.venue"), venue_name or r("papers.readme.no_venue")))
    out.append(
        r.meta(
            r("papers.readme.label.counts"),
            r(
                "papers.readme.counts",
                references=references,
                excluded_references=excluded_references,
                runs=runs,
                excluded_runs=excluded_runs,
            ),
        )
    )
    out.append("")

    out += [f"## {r('papers.readme.heading.contents')}", ""]
    files = ["manifest", "outline", "cards", "references", "excluded", "evidence"]
    if venue_name:
        files.append("venue")
    out += [f"- {r(f'papers.readme.file.{name}')}" for name in files]
    out += ["", f"## {r('papers.readme.heading.usage')}", ""]
    out += [f"{i}. {r(f'papers.readme.usage.{i}')}" for i in range(1, 6)]
    out += ["", r("papers.readme.no_full_texts"), ""]

    out += [f"## {r('papers.readme.heading.honesty')}", "", r("papers.readme.honesty_intro"), ""]
    out += [
        f"| {r('papers.readme.col.point')} | {r('papers.readme.col.claim')} | "
        f"{r('papers.readme.col.status')} | {r('papers.readme.col.evidence')} |",
        "|---|---|---|---|",
    ]
    for p in points:
        n = notes.get(p.id, PointNotes())
        evidence = []
        if p.reasoning_check is None:
            passed = sum(1 for rv in p.reasoning_reviews if rv.passed)
            evidence.append(r("papers.readme.reviews", passed=passed, total=len(p.reasoning_reviews)))
        evidence.append(r("papers.readme.runs", count=len(n.runs)))
        claim = _clean(p.claimed_delta) or _clean(p.hypothesis) or r("points.view.none")
        status = status_text(p, locale)
        if not verified.get(p.id):
            status = f"{status} ⚠"
        out.append(f"| {p.id} | {_cell(claim)} | {_cell(status)} | {_cell(r.sep().join(evidence))} |")
    out += ["", r("papers.readme.honesty_rule"), ""]

    out += [f"## {r('papers.readme.heading.questions')}", ""]
    lines = [
        r("papers.readme.point_prefix", point=p.id, text=_question_line(r, q))
        for p in points
        for q in notes.get(p.id, PointNotes()).questions
    ]
    out += _bullets(lines, r("papers.readme.no_questions"))
    assumptions = [
        r("papers.readme.point_prefix", point=p.id, text=_assumption_line(r, a))
        for p in points
        for a in notes.get(p.id, PointNotes()).assumptions
    ]
    if assumptions:
        out += ["", f"## {r('papers.readme.heading.assumptions')}", ""]
        out += [f"- {line}" for line in assumptions]
    out += ["", f"## {r('papers.readme.heading.warnings')}", ""]
    out += _bullets((warning_text(w, locale) for w in warnings), r("papers.readme.no_warnings"))
    return _join(out)


def warning_text(warning: Mapping[str, Any], locale: str) -> str:
    """Localized text of a manifest warning (``papers.warning.<code>``)."""
    args = {k: str(v) for k, v in warning.items() if k != "code" and v is not None}
    args.setdefault("point_id", "")
    args.setdefault("detail", "")
    if warning["code"] == "point_not_verified" and args["detail"]:
        status_key = f"points.status.{args['detail']}"
        label = t(status_key, locale)
        args["detail"] = args["detail"] if label == status_key else label
    return t(f"papers.warning.{warning['code']}", locale, **args)


# ============================================================================================
# outline
# ============================================================================================


def _objections(r: _T, point: ResearchPoint) -> list[str]:
    """What the reasoning check left open on a point, each with how far it was settled and its repair."""
    out = []
    for item in point.reasoning_check.defects if point.reasoning_check else []:
        if item.done:
            continue
        args = {"point": point.id, "id": _cell(item.id), "text": _cell(item.statement)}
        if item.state == "todo":
            out.append(f"- [ ] {r('papers.outline.objection', **args)}")
        else:
            out.append(f"- [ ] {r('papers.outline.objection_state', state=r(f'points.review.group.{item.state}'), **args)}")
        opinion = item.check
        if opinion and (dispute := dispute_key(item.severity, opinion.verdict)):
            out.append(f"  - {r(dispute)}")
        if item.note and item.note != "no_repair":
            key = f"points.review.note.{item.note}"
            text = r(key)
            out.append(f"  - {_cell(item.note) if text == key else text}")
        if repair := item.repair or (opinion.repair if opinion else ""):
            out.append(f"  {r.meta(r('points.review.repair'), _cell(repair))}")
    return out


def render_outline(
    *,
    locale: str,
    points: Sequence[ResearchPoint],
    paper_type: str,
    venue: VenueProfile | None,
    references: Sequence[str],
    runs: Mapping[str, Sequence[str]],
    skill_version: str | None,
) -> str:
    """``outline.md``: the 11-step structure of the paper-drafting skill as a section skeleton, with
    the points' own material placed where it belongs. Everything else stays a visible TODO."""
    r = _T(locale)
    todo = r("papers.outline.todo")
    out = [f"# {r('papers.outline.title')}", "", f"> {r('papers.outline.source', version=skill_version or '—')}", ""]
    out.append(r.meta(r("papers.readme.label.paper_type"), r(f"papers.paper_type.{paper_type}")))
    if venue is not None:
        out.append(r.meta(r("papers.readme.label.venue"), f"{r.text(venue.name)} (`{venue.id}`)"))
        if venue.length is not None and (venue.length.pages or venue.length.words):
            out.append(r.meta(r("papers.venue.label.length"), _length(r, venue)))
    out.append("")
    if objections := [line for p in points for line in _objections(r, p)]:
        out += [f"## {r('papers.outline.objections')}", "", r("papers.outline.objections_hint"), "", *objections, ""]

    def section(key: str, step: str, body: list[str], *, rule: bool = False) -> None:
        where = r("papers.outline.rule", rule=step) if rule else r("papers.outline.steps", steps=step)
        out.extend([f"## {r(f'papers.outline.section.{key}')}", "", f"_{where}_", ""])
        out.extend(body)
        out.append("")

    keywords = r.sep().join(" ".join(_clean(p.title).split()) for p in points)
    section("title", "10", [f"- {r('papers.outline.title_hint', titles=keywords)}", f"- {todo}"])
    section(
        "abstract",
        "9",
        [f"- {r(f'papers.outline.abstract.{k}')}" for k in ("problem", "contribution", "mechanism", "advantage")]
        + [f"- {todo}"],
    )
    claims = []
    for p in points:
        claim = _clean(p.claimed_delta) or _clean(p.hypothesis)
        if claim:
            claims.append(f"- {r('papers.outline.claim', point=p.id, claim=_cell(claim))}")
    section(
        "introduction",
        "2, 4",
        [f"- {r('papers.outline.intro.flow')}", f"- {r('papers.outline.intro.no_naive')}"]
        + (claims or [f"- {todo}"])
        + ["", f"**{r('papers.outline.claim_plan')}**", ""]
        + [
            f"| {r('papers.readme.col.point')} | {r('papers.outline.col.evidence')} |",
            "|---|---|",
        ]
        + [
            f"| {p.id} | {_cell(r.sep().join(runs.get(p.id, [])) or r('papers.outline.evidence_missing'))} |"
            for p in points
        ],
    )
    cite = r.sep().join(f"[@{k}]" for k in references) or r("points.view.none")
    section(
        "related_work",
        "7",
        [f"- {r('papers.outline.related.rule')}", f"- {r('papers.outline.related.keys', keys=cite)}", f"- {todo}"],
    )
    method = [f"- {r('papers.outline.method.module')}"]
    for p in points:
        if _clean(p.method):
            method.append(f"- {r('papers.outline.from_point', point=p.id, text=_cell(_clean(p.method)))}")
    section("method", "3, 4", [*method, f"- {todo}"])
    if paper_type == "empirical":
        section(
            "experiments",
            "5, 6",
            [f"- {r(f'papers.outline.experiments.{k}')}" for k in ("compare", "ablate", "limits", "numbers")]
            + [f"- {todo}"],
        )
    else:
        upgrades = [
            f"- {r('papers.outline.from_point', point=p.id, text=_cell(p.validation.upgrade_experiment))}"
            for p in points
            if p.validation.upgrade_experiment
        ]
        section(
            "analysis",
            "5",
            [f"- {r(f'papers.outline.analysis.{k}')}" for k in ("argument", "assumptions", "upgrade")]
            + upgrades
            + [f"- {todo}"],
        )
    risks = [f"- {r('papers.outline.from_point', point=p.id, text=_cell(risk))}" for p in points for risk in p.risks]
    section("conclusion", "9", [f"- {r('papers.outline.conclusion.limits')}", *risks, f"- {todo}"])
    disclosure = [f"- {r('papers.outline.disclosure.rule')}"]
    if venue is not None and venue.ai_policy is not None:
        disclosure.append(f"- {r('papers.outline.disclosure.policy', policy=_cell(venue.ai_policy.summary))}")
    else:
        disclosure.append(f"- {r('papers.outline.disclosure.unknown')}")
    section("disclosure", "6", disclosure, rule=True)
    out += [f"## {r('papers.outline.checklist')}", ""]
    out += [f"- [ ] {r(f'papers.outline.check.{i}')}" for i in range(1, 6)]
    return _join(out)


# ============================================================================================
# venue requirements
# ============================================================================================


def _length(r: _T, profile: VenueProfile) -> str:
    length = profile.length
    if length is None:
        return r("papers.venue.unknown")
    parts = []
    if length.pages:
        parts.append(r("papers.venue.pages", count=length.pages))
    if length.words:
        parts.append(r("papers.venue.words", count=length.words))
    return r.sep().join(parts) or r("papers.venue.unknown")


def _flag(r: _T, value: bool | None) -> str:
    if value is None:
        return r("papers.venue.unknown")
    return r("points.view.yes") if value else r("points.view.no")


def render_venue(
    profile: VenueProfile,
    *,
    locale: str,
    outdated: Sequence[str],
    own: bool = False,
    unconfirmed: Sequence[str] = (),
) -> str:
    """``venue/requirements.md``: what the target asks of a paper (scope, format, AI-use policy)."""
    r = _T(locale)
    out = [f"# {r('papers.venue.title', name=r.text(profile.name))}", ""]
    out.append(r.meta(r("papers.venue.label.id"), f"`{profile.id}`"))
    out.append(r.meta(r("points.view.label.profile_version"), profile.profile_version))
    if profile.systems:
        ranks = r.sep().join(f"{k} {v.tier}" for k, v in sorted(profile.systems.items()))
        out.append(r.meta(r("papers.venue.label.ranks"), ranks))
    out.append("")
    if outdated:
        out += [f"> ⚠ {r('papers.venue.outdated', fields=r.sep().join(outdated))}", ""]
    if own:
        line = r("venues.pack.own_profile")
        if unconfirmed:
            line += " " + r("venues.unconfirmed.fields", fields=r.sep().join(unconfirmed))
        out += [f"> {_cell(line)}", ""]

    out += [f"## {r('papers.venue.heading.scope')}", "", r.text(profile.scope.summary), ""]
    if profile.scope.url:
        out += [r.meta(r("papers.venue.label.source"), profile.scope.url), ""]
    if profile.scope.topics:
        out.append(r.meta(r("papers.venue.label.topics"), r.sep().join(profile.scope.topics)))
        out.append("")

    out += [f"## {r('papers.venue.heading.format')}", ""]
    out.append(r.meta(r("papers.venue.label.length"), _length(r, profile)))
    if profile.length is not None and profile.length.notes:
        out.append(r.meta(r("papers.venue.label.length_notes"), _cell(profile.length.notes)))
    if profile.article_types:
        out.append(r.meta(r("papers.venue.label.article_types"), r.sep().join(a.value for a in profile.article_types)))
    if profile.template:
        out.append(r.meta(r("papers.venue.label.template"), profile.template))
    if profile.languages:
        out.append(r.meta(r("papers.venue.label.languages"), r.sep().join(profile.languages)))
    out.append("")

    if profile.review_criteria:
        out += [f"## {r('papers.venue.heading.criteria')}", ""]
        for c in profile.review_criteria:
            desc = f": {_cell(c.description)}" if c.description else ""
            out.append(f"- {r.text(c.name)} ({_num(c.weight)}){desc}")
        out.append("")
    bar = profile.evidence_bar
    out += [f"## {r('papers.venue.heading.evidence')}", ""]
    out.append(r.meta(r("papers.venue.label.requires_experiment"), _flag(r, bar.requires_experiment)))
    if bar.min_seeds:
        out.append(r.meta(r("papers.venue.label.min_seeds"), bar.min_seeds))
    if bar.notes:
        out.append(r.meta(r("papers.venue.label.notes"), _cell(bar.notes)))
    out.append("")

    out += [f"## {r('papers.venue.heading.ai_policy')}", ""]
    policy = profile.ai_policy
    if policy is None:
        out.append(r("papers.venue.no_ai_policy"))
    else:
        out.append(_clean(policy.summary))
        out.append("")
        out.append(r.meta(r("papers.venue.label.disclosure_required"), _flag(r, policy.disclosure_required)))
        out.append(r.meta(r("papers.venue.label.ai_text_allowed"), _flag(r, policy.ai_text_allowed)))
        out.append(r.meta(r("papers.venue.label.ai_authorship_allowed"), _flag(r, policy.ai_authorship_allowed)))
        if policy.url:
            out.append(r.meta(r("papers.venue.label.source"), policy.url))
        if policy.retrieved_at:
            out.append(r.meta(r("papers.venue.label.retrieved_at"), policy.retrieved_at.isoformat()))
        if policy.expires_at:
            out.append(r.meta(r("papers.venue.label.expires_at"), policy.expires_at.isoformat()))
    out.append("")
    if profile.warnings:
        out += [f"## {r('papers.venue.heading.warnings')}", ""]
        for w in profile.warnings:
            note = f": {_cell(w.note)}" if w.note else ""
            out.append(f"- `{w.code}`{note}")
        out.append("")
    if profile.disclaimer is not None:
        out += [f"_{_cell(r.text(profile.disclaimer))}_", ""]
    out.append(r("points.view.no_probability"))
    return _join(out)
