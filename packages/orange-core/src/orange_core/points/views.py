"""Generated Markdown views of research points (plan §5.1 file-authority rules).

For every point Orange writes ``points/<id>-<slug>/`` with::

    point.md      the card; the sections title / problem / hypothesis / motivation / method are
                  editable and can be imported with ``orange point sync`` (:func:`sync_from_markdown`)
    evidence.md   closest work, scores with evidence and anchors, rigor checklist, provenance
    critique.md   conclusion, gates, risks, judge rationales and disagreement, history
    venue-fit.md  the venue-fit matrix and the gap lists

The event log is authoritative; these files are views. Each file starts with a machine header::

    <!-- orange:generated id=P0007 revision=5 file=point.md hashes=title:1a2b3c4d5e6f,... -->

followed by a localized notice (workspace ``ui_locale``) explaining that the file is generated and
how to edit it. ``revision`` is the point revision the view was rendered from and ``hashes`` are
digests of the editable sections as rendered, so :func:`sync_from_markdown` can tell user edits from
changes made to the point since (three-way comparison per field). Editable sections are delimited
by ``<!-- orange:begin <field> -->`` / ``<!-- orange:end <field> -->`` lines, independent of the locale.
A line of a section body that itself starts with ``<!-- orange:`` (after any backslashes) is written
with one more leading backslash and read back without it, so card text can never close a section
early. The title is always rendered (and hashed) as one line.

:func:`write_views` never overwrites a ``point.md`` that holds edits not yet synced (unless
``force=True``); the other three files are always regenerated.
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import tempfile
import unicodedata
import weakref
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from orange_core.errors import NotFoundError, ValidationFailed
from orange_core.i18n import t
from orange_core.points.model import (
    REVERIFIABLE,
    DimensionScore,
    ExperimentEvidence,
    PointSummary,
    ReasoningCheck,
    ResearchPoint,
    ReviewDefect,
    ValidationKind,
    check_outdated,
    dispute_key,
    earlier_review_rule,
    open_fixes,
    review_note,
)
from orange_core.points.plan_text import answer_text, plan_lines
from orange_core.points.scoring import is_legacy
from orange_core.points.states import PointStatus
from orange_core.shared_types import PRE_DIMENSIONS, Dimension, EvidenceType, RigorItem

if TYPE_CHECKING:  # pragma: no cover
    from orange_core.events import Event
    from orange_core.workspace import Workspace

__all__ = [
    "EDITABLE_VIEW_FIELDS",
    "VIEW_FILES",
    "FieldConflict",
    "PointViewMissing",
    "SyncResult",
    "ViewHeader",
    "WrittenViews",
    "conclusion_text",
    "evidence_lines",
    "has_unsynced_edits",
    "parse_point_md",
    "remove_views",
    "render_views",
    "review_lines",
    "set_composites_resolver",
    "slugify",
    "status_text",
    "subscribe_views",
    "sync_from_markdown",
    "views_dir",
    "write_all_views",
    "write_views",
]

log = logging.getLogger(__name__)

VIEW_FILES: tuple[str, ...] = ("point.md", "evidence.md", "critique.md", "venue-fit.md")
#: Sections of point.md that ``orange point sync`` imports.
EDITABLE_VIEW_FIELDS: tuple[str, ...] = ("title", "problem", "hypothesis", "motivation", "method")

_SLUG_MAX = 40
_CJK_RE = re.compile(
    r"[\u2e80-\u2fdf\u3000-\u30ff\u3100-\u31ff\u3200-\u9fff\ua960-\ua97f\uac00-\ud7ff"
    r"\uf900-\ufaff\ufe30-\ufe4f\uff00-\uffef\U00020000-\U0003134f]"
)
_HEADER_RE = re.compile(r"^<!--\s*orange:generated\s+(?P<attrs>.*?)\s*-->\s*$", re.M)
_SECTION_RE = re.compile(
    r"^<!-- orange:begin (?P<name>[a-z_]+) -->[ \t]*\n(?P<body>.*?)^<!-- orange:end (?P=name) -->[ \t]*$",
    re.M | re.S,
)
#: Body lines that could be mistaken for Orange markers (escaped with one extra backslash).
_MARKER_LINE_RE = re.compile(r"^(?P<slashes>\\*)(?P<rest><!--\s*orange:)", re.M)
_ESCAPED_MARKER_RE = re.compile(r"^\\(?P<rest>\\*<!--\s*orange:)", re.M)
#: ATX heading prefix of the title line (``# `` .. ``###### ``).
_HEADING_RE = re.compile(r"^#{1,6}(?:\s+|$)")
#: A view directory name is one safe path component (``<id>`` or ``<id>-<slug>``).
_SAFE_DIRNAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")


class PointViewMissing(NotFoundError):
    """``point.md`` of the point does not exist (run a view refresh first)."""

    code = "point.view_missing"


# --------------------------------------------------------------------------------------------
# slugs and paths
# --------------------------------------------------------------------------------------------


def slugify(title: str, max_len: int = _SLUG_MAX) -> str:
    """ASCII slug of ``title``: lower-case words joined by ``-``, at most ``max_len`` characters
    (cut at a word boundary when possible). Titles containing CJK characters give ``""`` (the
    directory is then named by the id only)."""
    if _CJK_RE.search(title):
        return ""
    ascii_text = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode("ascii")
    words = re.findall(r"[a-z0-9]+", ascii_text.lower())
    slug = ""
    for word in words:
        candidate = f"{slug}-{word}" if slug else word
        if len(candidate) > max_len:
            if not slug:
                slug = word[:max_len]
            break
        slug = candidate
    return slug.strip("-")


def views_dir(ws: Workspace, point: ResearchPoint) -> Path:
    """``<workspace>/points/<id>-<slug>`` (or ``points/<id>``).

    The directory is always a direct child of ``points/``: a name that is not one safe path
    component (e.g. a slug that bypassed validation) falls back to the id; an unsafe id raises
    :class:`~orange_core.errors.ValidationFailed`.
    """
    for name in (point.views_dirname(), point.id):
        if _SAFE_DIRNAME_RE.fullmatch(name):
            return ws.paths.points / name
        log.warning("points: unsafe view directory name %r for %s", name, point.id)
    raise ValidationFailed(
        f"research point id {point.id!r} cannot name a directory", details={"point_id": point.id}
    )


# --------------------------------------------------------------------------------------------
# rendering
# --------------------------------------------------------------------------------------------


def _norm(text: str | None) -> str:
    """Canonical form of an editable section: trailing spaces and surrounding blank lines removed."""
    if not text:
        return ""
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    return "\n".join(lines).strip("\n").strip()


def _digest(text: str) -> str:
    return hashlib.sha256(_norm(text).encode("utf-8")).hexdigest()[:12]


def _title_line(title: str | None) -> str:
    """The title as rendered in ``point.md``: one line, whitespace runs collapsed."""
    return " ".join(_norm(title).split())


def _escape_markers(body: str) -> str:
    """Add one leading backslash to body lines that look like Orange markers."""
    return _MARKER_LINE_RE.sub(lambda m: "\\" + m.group("slashes") + m.group("rest"), body)


def _unescape_markers(body: str) -> str:
    """Inverse of :func:`_escape_markers`."""
    return _ESCAPED_MARKER_RE.sub(lambda m: m.group("rest"), body)


def _current_value(point: ResearchPoint, name: str) -> str:
    """Canonical (rendered) value of the editable section ``name`` of ``point``."""
    value = getattr(point, name)
    return _title_line(value) if name == "title" else _norm(value)


def _cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return text.replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


def _num(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{value:.2f}".rstrip("0").rstrip(".") if value % 1 else str(int(value))


class _R:
    """Tiny helper binding the locale for ``t``."""

    def __init__(self, locale: str, currency: str = "USD", usd_to_cny: float | None = None) -> None:
        self.locale = locale
        self.currency = currency
        self.usd_to_cny = usd_to_cny

    def cost(self, usd: float) -> str:
        """A cost in US dollars, shown in the workspace's display currency (``[budget] currency``)."""
        if self.currency == "CNY" and self.usd_to_cny:
            return self("points.view.cost_cny", amount=round(usd * self.usd_to_cny, 2))
        return self("points.view.cost_usd", amount=round(usd, 4))

    def __call__(self, key: str, **args: Any) -> str:
        return t(key, self.locale, **args)

    def status(self, point: ResearchPoint | PointSummary) -> str:
        if point.status is PointStatus.VERIFIED and point.evidence_type is not None:
            if isinstance(point, ResearchPoint):
                check = point.reasoning_check
                fixes, outdated = len(open_fixes(check)) if check else None, check_outdated(point)
            else:
                fixes, outdated = point.open_fixes, point.check_outdated
            if point.evidence_type is EvidenceType.REASONING:
                if outdated:
                    return self("points.status_label.verified_revision_unchecked")
                if fixes is not None:
                    return self("points.status_label.verified_reasoning_checked", n=fixes)
            return self(f"points.status_label.verified_{point.evidence_type.value}")
        return self(f"points.status.{point.status.value}")

    def meta(self, label_key: str, value: Any) -> str:
        """``- **Label:** value`` with the locale's punctuation."""
        return self("points.view.meta_line", label=self(label_key), value=str(value))

    def optional(self, key: str, fallback: str) -> str:
        """``key`` translated, or ``fallback`` when the catalog has no such key."""
        text = self(key)
        return fallback if text == key else text


def _header(point: ResearchPoint, file_name: str, hashes: dict[str, str] | None = None) -> str:
    attrs = f"id={point.id} revision={point.revision} file={file_name}"
    if hashes:
        attrs += " hashes=" + ",".join(f"{k}:{v}" for k, v in hashes.items())
    return f"<!-- orange:generated {attrs} -->"


def _notice(r: _R, point: ResearchPoint, editable: bool) -> str:
    key = "points.view.notice_editable" if editable else "points.view.notice_readonly"
    text = r(key, id=point.id).replace("-->", "—>")
    return f"<!-- {text} -->"


def _section(name: str, body: str) -> list[str]:
    lines = [f"<!-- orange:begin {name} -->"]
    if body:
        lines.append(_escape_markers(body))
    lines.append(f"<!-- orange:end {name} -->")
    return lines


def _conclusion_line(r: _R, point: ResearchPoint) -> str | None:
    c = point.conclusion
    if c is None:
        return None
    args = dict(c.args)
    text = r(
        "points.view.conclusion_line",
        verdict=r(f"points.conclusion.{c.value.value}"),
        reason=r(c.reason_key, **args),
        next_step=r(c.next_step_key, **args),
    )
    if c.note:
        text = r("points.view.with_note", text=text, note=c.note)
    return text


def status_text(point: ResearchPoint | PointSummary, locale: str) -> str:
    """Localized status of ``point`` (verified points name their evidence type)."""
    return _R(locale).status(point)


def conclusion_text(point: ResearchPoint, locale: str) -> str | None:
    """Localized one-line conclusion (verdict, reason, next step), ``None`` when there is none."""
    return _conclusion_line(_R(locale), point)


def _render_point_md(r: _R, point: ResearchPoint) -> str:
    fields = {name: _current_value(point, name) for name in EDITABLE_VIEW_FIELDS}
    hashes = {name: _digest(value) for name, value in fields.items()}
    out: list[str] = [_header(point, "point.md", hashes), _notice(r, point, editable=True), ""]
    out += _section("title", f"# {fields['title']}")
    out.append("")
    meta = [
        ("points.view.label.status", r.status(point)),
        ("points.view.label.origin", r(f"points.origin.{point.origin.value}")),
    ]
    if point.stage is not None:
        meta.append(("points.view.label.stage", r(f"points.stage.{point.stage.value}")))
    conclusion = _conclusion_line(r, point)
    if conclusion:
        meta.append(("points.view.label.conclusion", conclusion))
    flags = [
        r(f"points.flag.{name}")
        for name in ("needs_input", "paused", "failed", "stale")
        if _flag(point, name)
    ]
    if flags:
        meta.append(("points.view.label.flags", r("points.view.list_separator").join(flags)))
    if point.primary_venue:
        meta.append(("points.view.label.primary_venue", point.primary_venue))
    meta.append(("points.view.label.cost", r.cost(point.cost_usd)))
    out += [r.meta(label, value) for label, value in meta]
    out.append("")
    for name in ("problem", "hypothesis", "motivation", "method"):
        out.append(f"## {r(f'points.view.heading.{name}')}")
        out.append("")
        out += _section(name, fields[name])
        out.append("")
    if point.claimed_delta:
        out += [
            f"## {r('points.view.heading.claimed_delta')}",
            "",
            _escape_markers(_norm(point.claimed_delta)),
            "",
        ]
    v = point.validation
    out += [f"## {r('points.view.heading.validation')}", ""]
    out.append(r.meta("points.view.label.validation_kind", r(f"points.validation_kind.{v.kind.value}")))
    for key, value in (
        ("mve_plan", v.mve_plan),
        ("success_threshold", v.success_threshold),
        ("kill_criteria", v.kill_criteria),
        ("upgrade_experiment", v.upgrade_experiment),
    ):
        if value:
            out.append(r.meta(f"points.view.label.{key}", _cell(value)))
    out.append("")
    res = point.resources
    if res.datasets or res.compute or res.est_cost_cny is not None:
        out += [f"## {r('points.view.heading.resources')}", ""]
        if res.datasets:
            out.append(
                r.meta("points.view.label.datasets", r("points.view.list_separator").join(res.datasets))
            )
        if res.compute:
            out.append(r.meta("points.view.label.compute", _cell(res.compute)))
        if res.est_cost_cny is not None:
            out.append(
                r.meta("points.view.label.est_cost", r("points.view.cost_cny", amount=res.est_cost_cny))
            )
        out.append("")
    if point.risks:
        out += [f"## {r('points.view.heading.risks')}", ""]
        out += [f"- {_cell(risk)}" for risk in point.risks]
        out.append("")
    out += _scores_table(r, point)
    if point.experiment_evidence is not None:
        out += evidence_lines(point.experiment_evidence, r.locale)
    return "\n".join(out).rstrip() + "\n"


def _flag(point: ResearchPoint, name: str) -> bool:
    return bool(getattr(point.flags, name))


def _scores_table(r: _R, point: ResearchPoint) -> list[str]:
    out = [f"## {r('points.view.heading.scores')}", ""]
    if not point.scores:
        return [*out, r("points.view.no_scores"), ""]
    if is_legacy(point):
        out += [r("points.view.legacy_scores", version=point.rubric_version or ""), ""]
    out += [
        f"| {r('points.view.col.dimension')} | {r('points.view.col.score')} | "
        f"{r('points.view.col.bar')} | {r('points.view.col.disagreement')} |",
        "|---|---|---|---|",
    ]
    for dim in (*PRE_DIMENSIONS, Dimension.E):
        score = point.scores.get(dim)
        if score is None:
            continue
        filled = round(score.value)
        bar = "█" * filled + "░" * (5 - filled)
        review = f" ⚠ {r('points.view.needs_review')}" if score.needs_human_review else ""
        if score.human_review is not None:
            review = f" ✓ {r('points.view.reviewed_by_you')}"
        out.append(
            f"| {r(f'points.dimension.{dim.value}')} | {_num(score.value)} | {bar} | "
            f"±{_num(score.disagreement)}{review} |"
        )
    return [*out, ""]


def _human_review_line(r: _R, score: DimensionScore) -> str | None:
    review = score.human_review
    if review is None:
        return None
    return r(
        "points.view.human_review_line",
        value=_num(review.value),
        previous=_num(review.previous_value),
        note=_cell(review.note),
        date=review.ts.strftime("%Y-%m-%d"),
    )


def _evidence_reason(r: _R, evidence: ExperimentEvidence) -> str:
    args: dict[str, Any] = {}
    if evidence.reason == "too_few_seeds":
        args = {"method": len(evidence.method.seeds), "baseline": len(evidence.baseline.seeds)}
    return r(f"points.evidence.reason.{evidence.reason}", **args)


def _evidence_date(evidence: ExperimentEvidence) -> str:
    return evidence.recorded_at.strftime("%Y-%m-%d") if evidence.recorded_at else "—"


def _evidence_num(value: float | None) -> str:
    return "—" if value is None else f"{value:.4g}"


def evidence_lines(evidence: ExperimentEvidence, locale: str) -> list[str]:
    """The experiment-evidence block shared by ``point.md`` and ``evidence.md`` (design §8.5):
    metric and direction, E with its explanation, arm statistics, p, the named runs, notes, the recording
    (actor / date / rule version) and a void warning. Run ids, metric and notes go through ``_cell``.
    """
    r = _R(locale)
    out = [f"## {r('points.evidence.title')}", ""]
    if evidence.void_runs:
        out += [r("points.evidence.void", runs=", ".join(_cell(v) for v in evidence.void_runs)), ""]
    if evidence.card_changed:
        out += [r("points.evidence.card_changed"), ""]
    if evidence.recorded_by is not None:
        out += [
            r(
                "points.evidence.recorded_by",
                actor=_cell(f"{evidence.recorded_by.kind}:{evidence.recorded_by.id}"),
                date=_evidence_date(evidence),
                version=_cell(evidence.rule_version),
            ),
            "",
        ]
    line = f"{_cell(evidence.metric)} · {r(f'points.evidence.better.{evidence.better}')}"
    if evidence.split:
        line += f" · {_cell(evidence.split)}"
    if evidence.unit:
        line += f" · {_cell(evidence.unit)}"
    out += [line, "", f"E = {evidence.e_score}/5 — {_evidence_reason(r, evidence)}", ""]
    if evidence.e_score < 3:
        out += [r("points.evidence.lowers_verdict"), ""]
    for arm, stats in (("method", evidence.method), ("baseline", evidence.baseline)):
        seeds = ", ".join(str(s) for s in stats.seeds) or "—"
        summary = r(
            "points.evidence.arm_stats",
            arm=r(f"points.evidence.arm.{arm}"),
            seeds=seeds,
            mean=_evidence_num(stats.mean),
            std=_evidence_num(stats.std),
        )
        out.append(f"- {summary}")
    if evidence.p_value is not None:
        out.append(f"- {r('points.evidence.p_value', p=_evidence_num(evidence.p_value))}")
    out.append("")
    for run in evidence.runs:
        arm = r(f"points.evidence.arm.{run.arm}")
        if run.used:
            state = r("points.evidence.used")
        else:
            state = r(f"points.evidence.run_reason.{run.reason}") if run.reason else r("points.view.no")
        if run.metric:
            value = f"{run.metric} ({run.split})" if run.split else run.metric
            state += r("points.evidence.other_name", value=_cell(value))
        out.append(f"- {arm}: `{_cell(run.run_id)}` — {state}")
    out.append("")
    if evidence.notes:
        out += [f"- {_cell(r(f'points.evidence.note.{note}'))}" for note in evidence.notes]
        out.append("")
    return out


def _plan_block(r: _R, evidence: ExperimentEvidence) -> list[str]:
    """What the experiment plan says about the evidence; nothing without a plan."""
    if evidence.plan is None:
        return []
    answers = [(item, answer_text(evidence, item, r.locale)) for item in evidence.plan.answers]
    lines = [r("points.view.meta_line", label=r(f"points.rigor.{item.value}"), value=_cell(text)) for item, text in answers]
    lines += [f"- {_cell(line)}" for line in plan_lines(evidence.plan, r.locale)]
    return [f"## {r('plans.evidence.title')}", "", *lines, ""]


def _defect_lines(r: _R, defect: ReviewDefect) -> list[str]:
    box = ("[x] " if defect.done else "[ ] ") if defect.state == "todo" else ""
    kind = r.optional(f"points.review.kind.{defect.kind}", defect.kind)
    out = [f"- {box}{_cell(defect.id)} ({_cell(kind)}) {_cell(defect.statement)}"]
    families = r("points.view.list_separator").join(_cell(f) for f in defect.raised_by)
    out.append(f"  - {r('points.review.raised_by', families=families)}")
    if defect.proof:
        out.append("  " + r.meta("points.review.proof", _cell(defect.proof)))
    if defect.work_key or defect.quote:
        source = " — ".join(_cell(s) for s in (defect.work_key, defect.quote) if s)
        out.append("  " + r.meta("points.review.source", source))
    if defect.repair:
        out.append("  " + r.meta("points.review.repair", _cell(defect.repair)))
    if defect.note and defect.note != "no_repair":
        out.append("  - " + r.optional(f"points.review.note.{defect.note}", _cell(defect.note)))
    opinion = defect.check
    if opinion:
        if dispute := dispute_key(defect.severity, opinion.verdict):
            out.append("  - " + r(dispute))
        label = r("points.review.second_opinion", family=_cell(opinion.family) or "—")
        verdict = r.optional(f"points.review.verdict.{opinion.verdict}", opinion.verdict)
        value = " — ".join(s for s in (verdict, _cell(opinion.reasoning)) if s)
        out.append("  " + r("points.view.meta_line", label=label, value=value))
        if opinion.repair:
            out.append("  " + r.meta("points.review.repair", _cell(opinion.repair)))
    if defect.state == "todo" and not defect.repair and not (opinion and opinion.repair):
        out.append("  - " + r("points.review.no_repair"))
    return out


def _defect_groups(r: _R, check: ReasoningCheck, heading: str) -> list[str]:
    out = []
    for state in ("fatal", "undecided", "todo"):
        defects = [d for d in check.defects if d.state == state]
        if not defects and state != "todo":
            continue
        out += [f"{heading} {r(f'points.review.group.{state}')}", ""]
        for defect in defects:
            out += _defect_lines(r, defect)
        if not defects:
            out.append(r("points.review.none_to_fix"))
        out.append("")
    return out


def review_lines(r: _R | str, point: ResearchPoint, *, level: int = 2) -> list[str]:
    """Reasoning check shared by the evidence view and the writing package's verification section."""
    check = point.reasoning_check
    if check is None:
        return []
    if isinstance(r, str):
        r = _R(r)
    heading = "#" * level
    out = [f"{heading} {r('points.review.heading')}", ""]
    outdated = check_outdated(point)
    if note := review_note(outdated, point.status, point.evidence_type):
        out += [r(note), ""]
    if not (outdated and check.outcome == "passed"):  # "no fatal flaw" was said of the earlier text
        out += [r(f"points.review.outcome.{check.outcome}", n=len(open_fixes(check))), ""]
    out += [r("points.review.limit"), ""]
    heading += "#"
    out += _defect_groups(r, check, heading)
    if point.reasoning_reviews:
        out += [f"{heading} {r('points.review.arguments')}", ""]
        for review in point.reasoning_reviews:
            out.append(f"- `{_cell(review.model)}` ({_cell(review.family)}) — {_cell(review.rationale)}")
        out.append("")
    if check.counterexamples:
        out += [f"{heading} {r('points.review.counterexamples')}", ""]
        for example in check.counterexamples:
            effect = r.optional(f"points.review.effect.{example.effect}", example.effect)
            out.append(f"- {_cell(example.family)} ({effect}) — {_cell(example.case)}")
        out.append("")
    return out


def _render_evidence_md(r: _R, point: ResearchPoint) -> str:
    out = [_header(point, "evidence.md"), _notice(r, point, editable=False), ""]
    out += [f"# {r('points.view.title.evidence', id=point.id, title=_cell(point.title))}", ""]
    out += [f"## {r('points.view.heading.closest_work')}", ""]
    if point.closest_work:
        out += [
            f"| {r('points.view.col.work')} | {r('points.view.col.year')} | {r('points.view.col.venue')} | "
            f"{r('points.view.col.verified')} | {r('points.view.col.differences')} |",
            "|---|---|---|---|---|",
        ]
        for work in point.closest_work:
            diffs = "; ".join(f"{k}: {v}" for k, v in work.differences.items())
            verified = r("points.view.yes") if work.verified else r("points.view.no")
            out.append(
                f"| {_cell(work.title)} (`{_cell(work.key)}`) | {work.year or ''} | {_cell(work.venue)} | "
                f"{verified} | {_cell(diffs)} |"
            )
    else:
        out.append(r("points.view.none"))
    out.append("")
    out += [f"## {r('points.view.heading.score_evidence')}", ""]
    if not point.scores:
        out += [r("points.view.no_scores"), ""]
    for dim in (*PRE_DIMENSIONS, Dimension.E):
        score = point.scores.get(dim)
        if score is None:
            continue
        level = max(0, min(5, round(score.value)))
        out.append(f"### {r(f'points.dimension.{dim.value}')} — {_num(score.value)}/5")
        out.append("")
        ev = point.experiment_evidence
        if dim is Dimension.E and ev is not None and ev.valid:
            # the E anchor ("could not be run" at 1) is wrong for a recorded experiment (design §8.5)
            out.append(f"> {_evidence_reason(r, ev)}")
        else:
            out.append(f"> {r(f'points.anchor.{dim.value}.{level}')}")
        out.append("")
        if score.evidence:
            out += [f"- {_cell(item)}" for item in score.evidence]
        else:
            out.append(f"- {r('points.view.no_evidence')}")
        out.append("")
    if point.experiment_evidence is not None:
        out += evidence_lines(point.experiment_evidence, r.locale)
        out += _plan_block(r, point.experiment_evidence)
    out += [f"## {r('points.view.heading.rigor')}", ""]
    ev = point.experiment_evidence
    if ev is not None:
        statement = "points.evidence.statement" if ev.plan is None else "points.evidence.statement_plan"
        out += [r(statement, date=_evidence_date(ev)), ""]
        if not ev.passes:
            out += [r("points.evidence.rigor_open"), ""]
    for item in RigorItem:
        value = point.rigor.get(item)
        mark = "x" if value is True else " "
        state = (
            r("points.view.rigor_pass")
            if value is True
            else r("points.view.rigor_fail")
            if value is False
            else r("points.view.rigor_unknown")
        )
        if ev is not None and ev.plan is not None and value is not None:
            state = r("plans.evidence.state", state=state, source=r(f"plans.evidence.by_{ev.answered_by(item)}"))
        if ev is not None and (note := _cell(ev.rigor_notes.get(item))):
            state += f" — {note}"
        out.append(f"- [{mark}] {r(f'points.rigor.{item.value}')} — {state}")
    out.append("")
    reasoning = (
        point.evidence_type is EvidenceType.REASONING or point.validation.kind is ValidationKind.REASONING
    )
    if point.reasoning_check or reasoning or point.reasoning_reviews:
        if point.reasoning_check:
            out += review_lines(r, point)
        else:
            out += [f"## {r('points.view.heading.reasoning_reviews')}", ""]
            if earlier_review_rule(point):
                again = "_verify" if point.status in REVERIFIABLE else ""
                out += [r(f"points.review.earlier_rule{again}"), ""]
            if not point.reasoning_reviews:
                out.append(f"- {r('points.view.none')}")
            for review in point.reasoning_reviews:
                verdict = r("points.view.rigor_pass") if review.passed else r("points.view.rigor_fail")
                out.append(f"- `{review.model}` ({review.family}): {verdict} — {_cell(review.rationale)}")
        if point.validation.upgrade_experiment:
            out.append(
                r.meta("points.view.label.upgrade_experiment", _cell(point.validation.upgrade_experiment))
            )
        out.append("")
    prov = point.provenance
    out += [f"## {r('points.view.heading.provenance')}", ""]
    sep = r("points.view.list_separator")
    out.append(r.meta("points.view.label.rubric_version", point.rubric_version or "—"))
    for label, values in (
        ("models", prov.models),
        ("prompts", prov.prompts),
        ("search_queries", prov.search_queries),
    ):
        if values:
            out.append(r.meta(f"points.view.label.{label}", sep.join(f"`{_cell(v)}`" for v in values)))
    if point.user_inputs is not None and point.user_inputs.papers:
        out.append(
            r.meta("points.view.label.user_papers", sep.join(_cell(p) for p in point.user_inputs.papers))
        )
    if point.user_inputs is not None and point.user_inputs.references:
        out += ["", f"### {r('points.view.heading.user_references')}", ""]
        for ref in point.user_inputs.references:
            line = f"- {_cell(ref.input)}: {r(f'points.reference.status.{ref.status}')}"
            if ref.work is not None:
                line += f" — `{_cell(ref.work.key)}` {_cell(ref.work.title)}"
            if ref.hidden_text_removed:
                line += f" ({r('points.view.reference_hidden_text')})"
            out.append(line)
    return "\n".join(out).rstrip() + "\n"


def _overall_rationales(point: ResearchPoint) -> dict[tuple[str, str], str]:
    """``{(model, family): rationale}`` of the judges that gave one reason for all their scores: the panel's
    calls do, and repeating it under every dimension buries what differs."""
    said: dict[tuple[str, str], list[str]] = {}
    for score in point.scores.values():
        for judge in score.judges:
            said.setdefault((judge.model, judge.family), []).append(judge.rationale)
    return {who: texts[0] for who, texts in said.items() if len(texts) > 1 and texts[0] and len(set(texts)) == 1}


def _render_critique_md(r: _R, point: ResearchPoint) -> str:
    out = [_header(point, "critique.md"), _notice(r, point, editable=False), ""]
    out += [f"# {r('points.view.title.critique', id=point.id, title=_cell(point.title))}", ""]
    conclusion = _conclusion_line(r, point)
    out += [f"## {r('points.view.heading.conclusion')}", "", conclusion or r("points.view.none"), ""]
    gates: list[str] = []
    if point.refuted_by is not None:
        gates.append(r("points.view.refuted_by", work=f"{point.refuted_by.title} ({point.refuted_by.key})"))
    if point.ethics_block:
        gates.append(r("points.view.ethics_block", reason=point.ethics_block))
    if point.flags.stale:
        reasons = r("points.view.list_separator").join(
            r(f"points.stale_reason.{code}") if _known_stale_reason(code) else code
            for code in point.flags.stale_reasons
        )
        gates.append(r("points.view.stale", reasons=reasons or "—"))
    if point.archive_reason:
        gates.append(r("points.view.archive_reason", reason=_reason_text(r, point.archive_reason)))
    if gates:
        out += [f"## {r('points.view.heading.gates')}", ""] + [f"- {_cell(g)}" for g in gates] + [""]
    if point.risks:
        out += [f"## {r('points.view.heading.risks')}", ""] + [f"- {_cell(x)}" for x in point.risks] + [""]
    if point.revisions:
        out += [f"## {r('points.view.heading.revisions')}", ""]
        out += [r("points.view.revised_summary", count=len(point.revisions)), ""]
        for idx, rev in enumerate(point.revisions, start=1):
            when = rev.ts.strftime("%Y-%m-%d %H:%M")
            model = rev.model or "—"
            if len(point.revisions) > 1:
                out += [f"### {r('points.view.revision_item', index=idx, date=when, model=model)}", ""]
            else:
                out += [r("points.view.revision_meta", date=when, model=model), ""]
            if rev.check is not None:
                out += _defect_groups(r, rev.check, "####" if len(point.revisions) > 1 else "###")
            if rev.changes:
                for change in rev.changes:
                    out.append(
                        r(
                            "points.view.revision_change",
                            objection=_cell(change.objection),
                            response=_cell(change.response),
                        )
                    )
                out.append("")
            earlier_hyp = rev.previous.get("hypothesis")
            if isinstance(earlier_hyp, str) and earlier_hyp.strip():
                out += [
                    r(
                        "points.view.field_line",
                        label=r("points.view.label.earlier_hypothesis"),
                        value=_cell(earlier_hyp),
                    ),
                    "",
                ]
    out += [f"## {r('points.view.heading.judges')}", ""]
    overall = _overall_rationales(point)
    if overall:
        out += [f"- `{model}` ({family}): {_cell(text)}" for (model, family), text in overall.items()] + [""]
    any_judge = False
    for dim in (*PRE_DIMENSIONS, Dimension.E):
        score = point.scores.get(dim)
        if score is None or not score.judges:
            continue
        any_judge = True
        flag = f" ⚠ {r('points.view.needs_review')}" if score.needs_human_review else ""
        out.append(f"### {r(f'points.dimension.{dim.value}')} (±{_num(score.disagreement)}){flag}")
        out.append("")
        for judge in score.judges:
            said = (judge.model, judge.family) in overall or not judge.rationale
            reason = "" if said else f": {_cell(judge.rationale)}"
            out.append(f"- `{judge.model}` ({judge.family}) {_num(judge.value)}{reason}")
        out.append("")
        reviewed = _human_review_line(r, score)
        if reviewed is not None:
            out += [reviewed, ""]
    if not any_judge:
        out += [r("points.view.none"), ""]
    out += [f"## {r('points.view.heading.history')}", ""]
    out += [
        f"| {r('points.view.col.time')} | {r('points.view.col.from')} | {r('points.view.col.to')} | "
        f"{r('points.view.col.action')} | {r('points.view.col.actor')} | {r('points.view.col.reason')} |",
        "|---|---|---|---|---|---|",
    ]
    for tr in point.history:
        action = r(f"points.action.{tr.action}")
        to = r(f"points.status.{tr.to.value}")
        if tr.stage is not None:
            to = r("points.view.with_note", text=to, note=r(f"points.stage.{tr.stage.value}"))
        out.append(
            f"| {tr.ts.strftime('%Y-%m-%d %H:%M')} | {r(f'points.status.{tr.from_.value}') if tr.from_ else '—'} | "
            f"{to} | {action} | {_cell(f'{tr.actor.kind}:{tr.actor.id}')} | {_cell(_history_reason(r, tr.reason))} |"
        )
    return "\n".join(out).rstrip() + "\n"


def _known_stale_reason(code: str) -> bool:
    return t(f"points.stale_reason.{code}", "en") != f"points.stale_reason.{code}"


def _reason_text(r: _R, reason: str) -> str:
    return r.optional(f"points.archive_reason.{reason}", reason)


_REASON_CODE_RE = re.compile(r"^[a-z][a-z0-9_]*$")


def _history_reason(r: _R, reason: str | None) -> str:
    """A history reason: internal codes (``verify_mode_auto``, ``below_bar``, ``aged_out``, a list
    such as ``passed,mve_fallback_reasoning`` …) are localized via ``points.transition_reason.*`` /
    ``points.archive_reason.*`` / ``explore.reason.*``; free text is shown as written."""
    if not reason:
        return ""
    codes = [c.strip() for c in reason.split(",") if c.strip()]
    if len(codes) > 1 and all(_REASON_CODE_RE.match(c) for c in codes):
        sep = "；" if r.locale.startswith("zh") else "; "
        return sep.join(_history_reason(r, c) for c in codes)
    text = r.optional(f"points.transition_reason.{reason}", "") or r.optional(f"explore.reason.{reason}", "")
    return text or _reason_text(r, reason)


def _composite_cell(value: float | None) -> str:
    return "—" if value is None else str(round(value))


def _render_venue_md(r: _R, point: ResearchPoint, composites: Mapping[str, float | None] | None = None) -> str:
    """The venue matrix: one row per target. With ``composites`` (target → 0–100 composite under the
    target's own weights, plan §5.3.1) every configured target gets a row with its score, also before it
    was assessed; without them only the assessed targets are listed."""
    out = [_header(point, "venue-fit.md"), _notice(r, point, editable=False), ""]
    out += [f"# {r('points.view.title.venue_fit', id=point.id, title=_cell(point.title))}", ""]
    verdicts = {v.target_id: v for v in point.venue_fit}
    targets = list(verdicts) if composites is None else list(dict.fromkeys([*composites, *verdicts]))
    if not targets:
        return "\n".join([*out, r("points.view.no_verdicts")]).rstrip() + "\n"
    score_head = f" {r('points.view.col.composite')} |" if composites is not None else ""
    out += [
        f"| {r('points.view.col.target')} |{score_head} {r('points.view.col.verdict')} | "
        f"{r('points.view.col.gaps')} | {r('points.view.col.confidence')} | {r('points.view.col.disagreement')} |",
        "|---|" + ("---|" if composites is not None else "") + "---|---|---|---|",
    ]
    for tid in targets:
        v = verdicts.get(tid)
        primary = " ★" if tid == point.primary_venue else ""
        score = f" {_composite_cell(composites.get(tid))} |" if composites is not None else ""
        if v is None:
            out.append(f"| {_cell(tid)}{primary} |{score} {r('points.view.not_assessed')} | — | — | — |")
            continue
        verdict = r(f"points.verdict.{v.level.value}")
        if tid in point.outdated_verdicts:
            verdict += f" ({r(f'points.view.outdated{_why(point, tid)}')})"
        out.append(
            f"| {_cell(tid)}{primary} |{score} {verdict} | {len(v.gaps)} | "
            f"{r(f'points.confidence.{v.confidence.value}')} | ±{_num(v.disagreement)} |"
        )
    out.append("")
    if not point.venue_fit:
        out += [r("points.view.no_verdicts"), ""]
    else:
        out += [r("points.view.no_probability"), ""]
    from orange_core.venues.record_text import flag_lines, profile_line, record_lines

    for v in point.venue_fit:
        out += [f"## {_cell(v.target_id)}", ""]
        if v.target_id in point.outdated_verdicts:
            out += [f"> {r(f'points.view.verdict_outdated{_why(point, v.target_id)}')}", ""]
        flags = flag_lines(v, r.locale)
        if flags:
            out += [f"> {_cell(line)}" for line in flags] + [""]
        if v.gaps:
            out += [r("points.view.label_line", label=r("points.view.label.gaps")), ""]
            out += [f"- {_cell(g)}" for g in v.gaps] + [""]
        if v.rationale:
            out += [
                r("points.view.field_line", label=r("points.view.label.rationale"), value=_cell(v.rationale)),
                "",
            ]
        own_line = profile_line(v, r.locale)
        if own_line:
            out += [f"_{_cell(own_line)}_", ""]
        elif v.profile_version:
            line = r(
                "points.view.plain_line",
                label=r("points.view.label.profile_version"),
                value=v.profile_version,
            )
            out += [f"_{_cell(line)}_", ""]
        out += record_lines(v, r.locale, escape=_cell)
    return "\n".join(out).rstrip() + "\n"


def _why(point: ResearchPoint, target: str) -> str:
    """Suffix of the "outdated" message keys for why the target's verdict is outdated."""
    return "_profile" if point.outdated_reasons.get(target) == "profile_changed" else ""


def render_views(
    point: ResearchPoint,
    locale: str = "en",
    *,
    currency: str = "USD",
    usd_to_cny: float | None = None,
    composites: Mapping[str, float | None] | None = None,
) -> dict[str, str]:
    """Render the four view files (pure): ``{file name: content}``. Costs are shown in ``currency``
    (``CNY`` converts with ``usd_to_cny``). ``composites`` (target → 0–100) adds the per-target score
    column of ``venue-fit.md``."""
    r = _R(locale, currency, usd_to_cny)
    return {
        "point.md": _render_point_md(r, point),
        "evidence.md": _render_evidence_md(r, point),
        "critique.md": _render_critique_md(r, point),
        "venue-fit.md": _render_venue_md(r, point, composites),
    }


CompositesResolver = Callable[[ResearchPoint], Mapping[str, float | None]]
"""Point → its per-target composites (``PointService.composites``); given by the server, which knows
each target's weight profile."""


# --------------------------------------------------------------------------------------------
# parsing + sync
# --------------------------------------------------------------------------------------------


@dataclass
class ViewHeader:
    """Machine header of a generated file."""

    id: str | None = None
    revision: int | None = None
    file: str | None = None
    hashes: dict[str, str] = field(default_factory=dict)


def _parse_header(text: str) -> ViewHeader | None:
    m = _HEADER_RE.search(text)
    if m is None:
        return None
    header = ViewHeader()
    for token in m.group("attrs").split():
        key, sep, value = token.partition("=")
        if not sep:
            continue
        if key == "id":
            header.id = value
        elif key == "revision":
            try:
                header.revision = int(value)
            except ValueError:
                header.revision = None
        elif key == "file":
            header.file = value
        elif key == "hashes":
            for pair in value.split(","):
                name, _, digest = pair.partition(":")
                if name and digest:
                    header.hashes[name] = digest
    return header


def parse_point_md(text: str) -> tuple[ViewHeader | None, dict[str, str]]:
    """Header and editable sections of a ``point.md`` (sections normalized; the title without ``#``)."""
    fields: dict[str, str] = {}
    for m in _SECTION_RE.finditer(text):
        name = m.group("name")
        if name not in EDITABLE_VIEW_FIELDS or name in fields:
            continue
        body = _norm(_unescape_markers(m.group("body")))
        if name == "title":
            body = " ".join(_HEADING_RE.sub("", line.strip()) for line in body.splitlines() if line.strip())
            body = " ".join(body.split())
        fields[name] = body
    return _parse_header(text), fields


class FieldConflict(BaseModel):
    """A section edited in ``point.md`` that also changed on the point since the view was written."""

    field: str
    file_value: str
    current_value: str


class SyncResult(BaseModel):
    """Result of :func:`sync_from_markdown`: apply ``patch`` with ``expected_revision=current_revision``."""

    point_id: str
    view_revision: int | None = None
    current_revision: int
    patch: dict[str, str] = Field(default_factory=dict)
    conflicts: list[FieldConflict] = Field(default_factory=list)
    missing_fields: list[str] = Field(default_factory=list)
    """Editable sections whose markers were removed from the file (left unchanged)."""

    @property
    def clean(self) -> bool:
        return not self.conflicts


def _user_edits(header: ViewHeader | None, fields: dict[str, str]) -> set[str]:
    """Fields whose file content differs from what was rendered (unknown base → every field)."""
    if header is None:
        return set(fields)
    return {name for name, value in fields.items() if header.hashes.get(name) != _digest(value)}


def sync_from_markdown(ws: Workspace, pid: str) -> SyncResult:
    """Compare the editable sections of ``point.md`` with the point.

    * a section the user did not edit is ignored (even if the point changed since — the view is
      merely stale);
    * an edited section becomes part of ``patch`` when the point's value is still the one the view
      was rendered from (or equals the edit);
    * an edited section whose point value changed meanwhile (the header ``revision`` differs and
      the value no longer matches the rendered digest) is a conflict.

    Nothing is written; apply ``patch`` with ``PointService.edit(pid, patch,
    expected_revision=result.current_revision)``.
    """
    from orange_core.points.service import PointNotFound

    point = ws.state.points.get(pid)
    if point is None:
        raise PointNotFound(f"research point {pid} does not exist", details={"point_id": pid})
    path = views_dir(ws, point) / "point.md"
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise PointViewMissing(
            f"{path} does not exist", details={"point_id": pid, "path": str(path)}
        ) from None
    header, fields = parse_point_md(text)
    result = SyncResult(
        point_id=pid,
        view_revision=header.revision if header else None,
        current_revision=point.revision,
        missing_fields=[f for f in EDITABLE_VIEW_FIELDS if f not in fields],
    )
    same_revision = header is not None and header.revision == point.revision
    for name in _user_edits(header, fields):
        file_value = fields[name]
        current = _current_value(point, name)
        if file_value == current:
            continue
        if name == "title" and not file_value:
            continue  # an empty title is never imported
        base = header.hashes.get(name) if header else None
        point_unchanged = same_revision or (base is not None and base == _digest(current))
        if point_unchanged:
            result.patch[name] = file_value
        else:
            result.conflicts.append(FieldConflict(field=name, file_value=file_value, current_value=current))
    result.conflicts.sort(key=lambda c: EDITABLE_VIEW_FIELDS.index(c.field))
    result.patch = {k: result.patch[k] for k in EDITABLE_VIEW_FIELDS if k in result.patch}
    return result


# --------------------------------------------------------------------------------------------
# writing
# --------------------------------------------------------------------------------------------


@dataclass
class WrittenViews:
    """What :func:`write_views` did."""

    directory: Path
    files: list[Path] = field(default_factory=list)
    kept_point_md: bool = False
    """True when ``point.md`` held unsynced edits and was left alone."""


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _locale(ws: Workspace) -> str:
    return ws.config.locale.ui_locale


def _currency(ws: Workspace) -> tuple[str, float | None]:
    """``([budget] currency, usd_to_cny)`` of the workspace (US dollars when unreadable)."""
    try:
        budget = ws.config.budget
        return str(budget.currency), float(budget.usd_to_cny)
    except Exception:  # pragma: no cover - the config validated when the workspace opened
        return "USD", None


def has_unsynced_edits(path: Path) -> bool:
    """True if the ``point.md`` at ``path`` has edited sections not yet imported."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False
    header, fields = parse_point_md(text)
    if header is None:
        return bool(fields)
    return bool(_user_edits(header, fields))


_COMPOSITES: weakref.WeakKeyDictionary[Workspace, CompositesResolver] = weakref.WeakKeyDictionary()


def set_composites_resolver(ws: Workspace, resolver: CompositesResolver | None) -> None:
    """Give the views of ``ws`` the per-target composites (``venue-fit.md`` score column); ``None``
    removes the resolver. The server sets it when it opens a workspace (it knows each target's weight
    profile); without one ``venue-fit.md`` lists only the assessed targets."""
    if resolver is None:
        _COMPOSITES.pop(ws, None)
    else:
        _COMPOSITES[ws] = resolver


def _composites(ws: Workspace, point: ResearchPoint) -> Mapping[str, float | None] | None:
    resolver = _COMPOSITES.get(ws)
    if resolver is None:
        return None
    try:
        return dict(resolver(point))
    except Exception as exc:  # a view must never fail because of a score
        log.warning("cannot compute the composites of %s: %s", point.id, exc)
        return None


def _write_point(ws: Workspace, point: ResearchPoint, *, force: bool) -> WrittenViews:
    directory = views_dir(ws, point)
    written = WrittenViews(directory=directory)
    currency, rate = _currency(ws)
    rendered = render_views(
        point, _locale(ws), currency=currency, usd_to_cny=rate, composites=_composites(ws, point)
    )
    for name, content in rendered.items():
        path = directory / name
        if name == "point.md" and not force and has_unsynced_edits(path):
            log.warning("%s has edits that were not synced; leaving it unchanged", path)
            written.kept_point_md = True
            continue
        try:
            if path.read_text(encoding="utf-8") == content:
                continue
        except FileNotFoundError:
            pass
        _atomic_write(path, content)
        written.files.append(path)
    return written


def write_views(ws: Workspace, pid: str, *, force: bool = False) -> WrittenViews:
    """(Re)write the four view files of ``pid``. Unchanged files are not touched; a ``point.md`` with
    unsynced edits is kept unless ``force``."""
    from orange_core.points.service import PointNotFound

    point = ws.state.points.get(pid)
    if point is None:
        raise PointNotFound(f"research point {pid} does not exist", details={"point_id": pid})
    return _write_point(ws, point.model_copy(deep=True), force=force)


def write_all_views(ws: Workspace, *, force: bool = False) -> list[WrittenViews]:
    """Rewrite the views of every point (archived ones included)."""
    points = [p.model_copy(deep=True) for p in list(ws.state.points.values())]
    return [_write_point(ws, p, force=force) for p in points]


def remove_views(ws: Workspace, point: ResearchPoint | str) -> bool:
    """Delete the generated view files of a point (only files carrying Orange's header) and the
    directory if it is then empty. Returns True if anything was removed."""
    candidates: list[Path] = []
    if isinstance(point, ResearchPoint):
        candidates.append(views_dir(ws, point))
        pid = point.id
    else:
        pid = point
    root = ws.paths.points
    if root.is_dir():
        candidates += [
            p for p in root.iterdir() if p.is_dir() and (p.name == pid or p.name.startswith(pid + "-"))
        ]
    removed = False
    for directory in dict.fromkeys(candidates):
        for name in VIEW_FILES:
            path = directory / name
            try:
                text = path.read_text(encoding="utf-8")
            except (FileNotFoundError, NotADirectoryError):
                continue
            header = _parse_header(text)
            if header is not None and header.id == pid:
                path.unlink()
                removed = True
        try:
            directory.rmdir()
        except OSError:
            pass
    return removed


def subscribe_views(ws: Workspace, *, composites: CompositesResolver | None = None) -> Callable[[], None]:
    """Keep views current: after each commit, rewrite the views of the points the new events touched
    (and remove those of purged points). ``composites`` is passed to :func:`set_composites_resolver`.
    Returns the unsubscribe function, which also removes that resolver (unless another one replaced it
    since): a resolver usually holds the workspace (a bound ``PointService.composites``), so a kept one
    would keep a closed workspace alive."""
    if composites is not None:
        set_composites_resolver(ws, composites)

    def on_events(events: Iterable[Event]) -> None:
        batch = list(events)
        seqs = {e.seq for e in batch}
        purged = {e.subject for e in batch if e.type == "point.purged" and e.subject}
        state = ws.state.points
        # Every reducer of the points slice records the seq that last changed a point, which also
        # covers cross-module events (question.*, budget.charged) without a point id of their own.
        changed = [pid for pid, seq in list(state.last_seq.items()) if seq in seqs]
        for pid in purged:
            remove_views(ws, pid)
        for pid in changed:
            if pid not in purged and pid in state.points:
                write_views(ws, pid)

    unsubscribe_events = ws.subscribe(on_events)

    def unsubscribe() -> None:
        unsubscribe_events()
        if composites is not None and _COMPOSITES.get(ws) is composites:
            set_composites_resolver(ws, None)

    return unsubscribe
