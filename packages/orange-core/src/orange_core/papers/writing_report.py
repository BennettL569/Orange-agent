"""The report of a writing job (``papers/<ID>/reports/<job>.md``; ``docs/dev/WRITING.md`` part 2 §7).

A pure function of the job's step results, in the workspace's ``agent_language``: what happened to
the outline (and its claims), each section (checked, repaired, how many constructs became a to-do
marker), the proposed references, the builds and fixes, the gates that still fail and what to do
next. It states facts only; it never says a paper will be accepted.
"""

from __future__ import annotations

from typing import Any

from orange_core.i18n import t

__all__ = ["gate_text", "render_write_report"]


def gate_text(gate: dict[str, Any], lang: str) -> str:
    """A failing gate of the submittable state in words, for the report of a job."""
    detail, problem = str(gate.get("detail") or ""), gate.get("problem")
    if isinstance(problem, dict):
        args = {k: v for k, v in problem.items() if k != "reason"}
        detail = t(f"errors.papers.template_invalid.reason.{problem.get('reason')}", lang, **args)
    elif gate.get("gate") == "template_language":
        detail = t(f"papers.language.{detail}", lang)
    return t(f"papers.gate.{gate.get('gate')}", lang, count=int(gate.get("count") or 0), items=", ".join(gate.get("items") or []),
             detail=detail, limit=int(gate.get("limit") or 0), counts=str(gate.get("counts") or "main_text"),
             own=bool(gate.get("own")))  # fmt: skip


def _section_line(item: dict[str, Any], headings: dict[str, str], lang: str) -> str:
    name = str(item.get("section"))
    heading = headings.get(name, name)
    if item.get("replaced"):
        state = t("papers.writing.report.section_replaced", lang)
    elif item.get("neutralized"):
        state = t("papers.writing.report.section_todos", lang, count=int(item["neutralized"]))
    elif item.get("repaired"):
        state = t("papers.writing.report.section_repaired", lang)
    else:
        state = t("papers.writing.report.section_ok", lang)
    todos = int(item.get("todos") or 0)
    extra = t("papers.writing.report.todo_markers", lang, count=todos) if todos else ""
    removed = int(item.get("raw_removed") or 0)
    if removed:
        extra += (" " if extra else "") + t("papers.writing.report.raw_removed", lang, count=removed)
    return f"- {heading} (`sections/{name}.tex`): {state}" + (f" {extra}" if extra else "")


def render_write_report(settings: dict[str, Any], job_id: str, payload: dict[str, Any]) -> str:
    lang = str(settings.get("locale") or "en")
    pid = settings["paper_id"]
    headings = {n: h for n, h in settings.get("sections") or []}
    out = [
        f"# {t('papers.writing.report.title', lang, job=job_id, paper=pid)}",
        "",
        t("papers.writing.report.outcome." + str(payload.get("outcome") or "done"), lang),
        "",
        f"## {t('papers.writing.report.outline_title', lang)}",
        "",
    ]
    counts = payload.get("outline_counts") or {}
    out.append(
        t(
            "papers.writing.report.outline",
            lang,
            rounds=int(payload.get("outline_rounds") or 0),
            grounded=int(counts.get("grounded", 0)),
            kept=int(counts.get("kept", 0)),
            weakened=int(counts.get("weakened", 0)),
            dropped=int(counts.get("dropped", 0)),
        )
    )
    out += ["", f"## {t('papers.writing.report.sections_title', lang)}", ""]
    sections = payload.get("sections") or []
    out += [_section_line(item, headings, lang) for item in sections]
    for name in payload.get("skipped") or []:
        out.append(f"- {headings.get(name, name)}: {t('papers.writing.report.section_skipped', lang)}")
    for name in payload.get("failed_sections") or []:
        out.append(f"- {headings.get(name, name)}: {t('papers.writing.report.section_failed', lang)}")
    for name in payload.get("too_long_sections") or []:
        out.append(f"- {headings.get(name, name)}: {t('papers.writing.report.section_too_long', lang)}")
    for name in payload.get("changed_sections") or []:
        out.append(f"- {headings.get(name, name)}: {t('papers.writing.report.section_changed', lang)}")
    if not (
        sections
        or payload.get("skipped")
        or payload.get("failed_sections")
        or payload.get("too_long_sections")
        or payload.get("changed_sections")
    ):
        out.append(t("papers.writing.report.no_sections", lang))
    out += ["", f"## {t('papers.writing.report.references_title', lang)}", ""]
    proposals = payload.get("proposals") or []
    if proposals:
        out.append(t("papers.writing.report.proposed", lang, count=len(proposals), paper=pid))
        out += [
            f"- {p['id']}: {p['description']} ({t('papers.writing.report.candidates', lang, count=int(p.get('candidates') or 0))})"
            for p in proposals
        ]
    elif payload.get("needed"):
        out.append(t("papers.writing.report.none_found", lang, count=int(payload["needed"])))
    else:
        out.append(t("papers.writing.report.none_needed", lang))
    if payload.get("lookups_failed"):
        out.append(t("papers.writing.report.lookups_failed", lang, count=int(payload["lookups_failed"])))
    out += ["", f"## {t('papers.writing.report.build_title', lang)}", ""]
    builds = payload.get("builds") or []
    last = builds[-1] if builds else None
    if last is None:
        out.append(t("papers.writing.report.not_built", lang))
    elif last.get("no_tex"):
        out.append(t("papers.writing.report.no_tex", lang))
    elif last.get("busy"):
        out.append(t("papers.writing.report.busy", lang))
    elif last.get("ok"):
        out.append(t("papers.writing.report.built", lang, pdf=str(last.get("pdf")), pages=int(last.get("pages") or 0),
                     builds=len(builds)))  # fmt: skip
    else:
        out.append(
            t("papers.writing.report.build_failed", lang, stage=str(last.get("stage")), builds=len(builds))
        )
        for err in (last.get("errors") or [])[:10]:
            where = str(err.get("file") or "")
            if err.get("line"):
                where += f":{err['line']}"
            code = str(err.get("code"))
            if code in ("missing_character", "missing_characters_truncated", "cjk_support_missing"):
                text = t(
                    f"papers.build.{code}",
                    lang,
                    key=err.get("key") or "",
                    token=err.get("token") or "",
                    detail=err.get("detail") or "",
                )
            else:
                text = code
            out.append(f"- {where} {text}".rstrip())
    for fix in payload.get("fixes") or []:
        out.append(
            t("papers.writing.report.fix", lang, round=int(fix.get("round") or 0), changed=len(fix.get("changed") or []),
              rejected=len(fix.get("rejected") or []))
        )  # fmt: skip
        kept = [r for r in fix.get("rejected") or [] if r.get("reason") == "changed_by_author"]
        if kept:
            out.append(t("papers.writing.report.fix_changed", lang, count=len(kept)))
    checks = payload.get("checks") or {}
    if checks:
        out += ["", f"## {t('papers.writing.report.checks_title', lang)}", ""]
        lint = checks.get("lint") or {}
        cite = checks.get("cite") or {}
        out.append(
            t(
                "papers.writing.report.lint",
                lang,
                findings=int(lint.get("findings") or 0),
                raw=int(lint.get("raw") or 0),
            )
        )
        out.append(
            t("papers.writing.report.cite", lang, cited=int(cite.get("cited") or 0), errors=int(cite.get("errors") or 0),
              todos=int(cite.get("todos") or 0))
        )  # fmt: skip
        gates = [g for g in checks.get("gates") or [] if isinstance(g, dict)]
        if gates:
            out.append(t("papers.writing.report.gates_failing", lang))
            out += [f"- {gate_text(g, lang)}" for g in gates]
        else:
            out.append(t("papers.writing.report.gates_pass", lang))
        out.append(t("papers.writing.report.status", lang, status=t("papers.status." + str(checks.get("status")), lang),
                     ai_use=int(checks.get("ai_use") or 0)))  # fmt: skip
    out += [
        "",
        f"## {t('papers.writing.report.next_title', lang)}",
        "",
        t("papers.writing.report.next", lang, paper=pid),
        "",
    ]
    return "\n".join(out)
