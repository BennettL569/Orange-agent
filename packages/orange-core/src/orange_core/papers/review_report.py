"""Report of a review job (``papers/<ID>/reports/<job>.md``, in the workspace's agent language).

Lists every round of the job (items per severity, items Orange dropped or lowered for lack of
evidence, hidden text stripped from the PDF), the revisions (each item mapped to its change), the
builds, the gates that still block "submittable" and where the review files are. Every heading says
that the review is a pre-submission self-check (投稿前自查).
"""

from __future__ import annotations

from typing import Any

from orange_core.i18n import t
from orange_core.papers.review import md_text as _md
from orange_core.papers.review import reviewer_label

__all__ = ["render_review_report"]


def render_review_report(settings: dict[str, Any], job_id: str, payload: dict[str, Any]) -> str:
    locale = str(settings.get("locale") or "en")

    def r(key: str, **args: Any) -> str:
        return t(f"papers.review.report.{key}", locale, **args)

    paper = settings.get("paper_id")
    lines = [f"# {r('title', paper=paper, job=job_id)}", ""]
    lines += [f"> {t('papers.review.md.self_check_notice', locale)}", ""]
    if settings.get("title"):
        lines += [f"**{_md(settings['title'])}**", ""]
    outcome = str(payload.get("outcome") or "done")
    reason = payload.get("reason")
    lines.append(r("outcome", outcome=t(f"papers.review.outcome.{outcome}", locale)))
    if reason:
        lines.append(r("reason", reason=t(f"papers.review.stop.{reason}", locale)))
    lines.append("")
    rounds = payload.get("rounds") or []
    lines += [f"## {r('rounds')}", ""]
    if not rounds:
        lines += [r("no_rounds"), ""]
    else:
        lines += [
            f"| {r('col.round')} | {r('col.blockers')} | {r('col.majors')} | {r('col.minors')} | "
            f"{r('col.dropped')} | {r('col.downgraded')} | {r('col.hidden')} |",
            "|---|---|---|---|---|---|---|",
        ]
        for rnd in rounds:
            lines.append(
                f"| {rnd.get('round')} | {int(rnd.get('blockers') or 0)} | {int(rnd.get('majors') or 0)} | "
                f"{int(rnd.get('minors') or 0)} | {int(rnd.get('dropped') or 0)} | {int(rnd.get('downgraded') or 0)} | "
                f"{int(rnd.get('hidden_pieces') or 0)} |"
            )
        lines.append("")
        for rnd in rounds:
            if rnd.get("failed_reviewers"):
                failed = ", ".join(reviewer_label(x, locale) for x in rnd["failed_reviewers"])
                lines.append(r("reviewer_failed", round=rnd.get("round"), reviewers=failed))
            if rnd.get("panel"):
                lines.append(
                    r("panel", round=rnd.get("round"), reviewers=int(rnd["panel"]),
                      set_aside=int(rnd.get("set_aside") or 0), disputed=", ".join(rnd.get("disputed") or []) or "-")
                )  # fmt: skip
        last = rounds[-1]
        open_blockers = last.get("open_blockers") or []
        lines.append(
            r("open_blockers", count=len(open_blockers), items=", ".join(open_blockers) or "-", round=last.get("round"))
        )
        lines.append(r("files", dir=f"{settings.get('dir')}/reviews/round-{last.get('round')}"))
        lines.append("")
    revisions = payload.get("revisions") or []
    if revisions:
        lines += [f"## {r('revisions')}", ""]
        for rev in revisions:
            lines.append(f"### {r('revision_round', round=rev.get('round'))}")
            for sec in rev.get("sections") or []:
                responses = sec.get("responses") or []
                counts = {a: sum(1 for x in responses if x.get("action") == a) for a in ("changed", "declined", "not_addressed")}
                lines.append(
                    "- "
                    + r("section_line", section=_md(sec.get("heading") or sec.get("section")),
                        status=t(f"papers.review.md.section_status.{sec.get('status')}", locale),
                        changed=counts["changed"], declined=counts["declined"], open=counts["not_addressed"])
                )  # fmt: skip
                notes = [n for n in sec.get("notes") or [] if str(n).strip()]
                if notes:
                    lines.append(
                        "  - " + r("notes", section=_md(sec.get("heading") or sec.get("section")),
                                   notes="; ".join(_md(n) for n in notes))
                    )  # fmt: skip
            if rev.get("unassigned"):
                lines.append("- " + r("unassigned", items=", ".join(rev["unassigned"])))
            lines.append("")
    builds = payload.get("builds") or []
    if builds:
        ok = sum(1 for b in builds if b.get("ok"))
        lines += [f"## {r('builds')}", "", r("builds_line", total=len(builds), ok=ok), ""]
    checks = payload.get("checks") or {}
    gates = checks.get("gates") or []
    lines += [f"## {r('gates')}", ""]
    if checks:
        if gates:
            for gate in gates:
                lines.append(
                    "- " + t(f"papers.gate.{gate.get('gate')}", locale, count=int(gate.get("count") or 0),
                            items=", ".join(gate.get("items") or []))
                )
        else:
            lines.append(r("gates_clear"))
    else:
        lines.append(r("gates_unknown"))
    lines.append("")
    lines.append(f"*{r('accept_hint', paper=paper)}*")
    return "\n".join(lines).rstrip() + "\n"
