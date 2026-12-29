"""Plain-text / Markdown lines for a verdict's data-quality flags and judgment record (plan §5.4 item 3
"判断记录", §5.21 "数据可能已过时", §5.4 item 5 "低置信度估计"). Used by ``venue-fit.md`` and the CLI;
the web renders the same fields itself. Every string comes from the locale catalogs.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from orange_core.i18n import t
from orange_core.shared_types import JudgmentRecord, VenueVerdict, VerdictLevel, VerdictScope

__all__ = ["flag_lines", "own_profile_line", "profile_line", "rank_text", "record_lines", "similarity_line"]

#: Threshold gaps that make a ``borderline`` verdict stop there for want of experiment evidence
#: (design §9): the hint is rendered from the code at display time, so older verdicts get it too.
_EVIDENCE_HINT_GAPS = frozenset({"evidence_missing", "experiment_required", "experiment_pending"})


def _sep(locale: str) -> str:
    return "、" if locale.lower().startswith("zh") else ", "


def similarity_line(scope: VerdictScope, locale: str) -> str:
    """The embedding-similarity line of a scope check (plan §5.4 item 2.1): with its basis (how many recent
    papers, the publication window, the model) when the record has it, else the bare value."""
    value = f"{scope.similarity:.2f}" if scope.similarity is not None else "-"
    if not scope.similarity_works or not scope.similarity_model:
        return t("venues.record.similarity", locale, value=value)
    window = scope.similarity_window or ""
    if window == "exemplars" or ".." not in window:
        return t(
            "venues.record.similarity_exemplars",
            locale,
            value=value,
            works=scope.similarity_works,
            model=scope.similarity_model,
        )
    start, end = window.split("..", 1)
    return t(
        "venues.record.similarity_basis",
        locale,
        value=value,
        works=scope.similarity_works,
        model=scope.similarity_model,
        start=start,
        end=end,
    )


def rank_text(ranks: Sequence[Any], locale: str) -> str:
    """``CCF: A, JCR: Q1 (2025, imported list)`` — ranks with their edition and origin."""
    from orange_core.venues.systems import system_label

    parts = []
    for r in ranks:
        meta = [x for x in (getattr(r, "edition", None),) if x]
        if getattr(r, "origin", "profile") == "import":
            meta.append(t("venues.rank.imported", locale))
        suffix = f" ({', '.join(meta)})" if meta else ""
        parts.append(f"{system_label(r.system, locale)}: {r.tier}{suffix}")
    return _sep(locale).join(parts)


def profile_line(verdict: VenueVerdict, locale: str) -> str:
    """"Profile: name (id version; your profile: …)" for a verdict made against an own profile, else ""."""
    return own_profile_line(
        locale,
        id=verdict.target_id,
        version=verdict.profile_version,
        layer=verdict.profile_layer,
        name=verdict.profile_name,
    )


def own_profile_line(
    locale: str | None, *, id: str, version: str | None, layer: str | None, name: str | None
) -> str:
    """:func:`profile_line` from the parts (the CLI holds verdicts as data); the name is what the profile
    was called when the verdict was made, so it outlives the profile."""
    if layer not in ("user", "workspace"):
        return ""
    return t(
        "venues.profile.line_named" if name else "venues.profile.line",
        locale,
        id=id,
        version=version or "",
        name=name or "",
        layer=t(f"venues.profile.layer.{layer}", locale),
    )


def flag_lines(verdict: VenueVerdict, locale: str) -> list[str]:
    """The "data may be outdated" and "low-confidence estimate" lines of a verdict (may be empty)."""
    out = []
    if verdict.stale_fields:
        out.append(t("venues.stale.fields", locale, fields=_sep(locale).join(verdict.stale_fields)))
    if verdict.unconfirmed_fields:
        out.append(
            t("venues.unconfirmed.fields", locale, fields=_sep(locale).join(verdict.unconfirmed_fields))
        )
    if verdict.low_confidence_only:
        out.append(t("venues.confidence.low_estimate", locale))
    return out


def record_lines(
    verdict: VenueVerdict, locale: str, *, escape: Callable[[str], str] = lambda s: s, bullet: str = "- "
) -> list[str]:
    """Markdown lines of the notes and the judgment record (``escape`` is applied to model text)."""
    from orange_core.venues.systems import system_label

    e = escape
    sep = _sep(locale)
    out: list[str] = []
    if verdict.notes:
        out += [f"**{t('venues.record.notes', locale)}**", ""]
        for note in verdict.notes:
            out.append(f"{bullet}{e(note.message)}")  # in the language of the assessment
        out.append("")
    record: JudgmentRecord | None = verdict.record
    out += [f"**{t('venues.record.title', locale)}**", ""]
    if record is None:
        return [*out, t("venues.record.none", locale), ""]
    if verdict.level is VerdictLevel.BORDERLINE and any(
        g.code in _EVIDENCE_HINT_GAPS for g in record.threshold_gaps
    ):
        out.append(f"{bullet}{t('venues.gap.evidence_hint', locale)}")
    if record.scope is not None:
        sv = t(f"venues.record.scope_verdict.{record.scope.verdict}", locale)
        out.append(f"{bullet}{t('venues.record.scope', locale, fit=record.scope.fit, verdict=sv)}")
        if record.scope.similarity is not None:
            out.append(f"{bullet}{e(similarity_line(record.scope, locale))}")
    if record.review_skipped:
        out.append(f"{bullet}{t('venues.record.skipped', locale)}")
    if record.judges:
        out.append(f"{bullet}{t('venues.record.judges', locale)}:")
        for j in record.judges:
            if j.level is None:
                line = t(
                    "venues.record.judge_failed",
                    locale,
                    model=j.model,
                    stance=j.stance + 1,
                    error=j.error or "",
                )
                out.append(f"  {bullet}{e(line)}")
                continue
            level = t(f"venues.level.{j.level.value}", locale)
            out.append(
                f"  {bullet}{e(t('venues.record.judge', locale, model=j.model, stance=j.stance + 1, level=level))}"
            )
            if j.rationale:
                out.append(f"    {bullet}{e(j.rationale)}")
            for key, items in (
                ("strengths", j.strengths),
                ("weaknesses", j.weaknesses),
                ("missing", j.missing),
            ):
                if items:
                    out.append(f"    {bullet}{t(f'venues.record.{key}', locale)}: {e(sep.join(items))}")
    if record.caps:
        caps = sep.join(t(f"venues.cap.{c}", locale) for c in record.caps)
        out.append(f"{bullet}{t('venues.record.caps', locale)}: {caps}")
    if record.composite is not None:
        out.append(f"{bullet}{t('venues.record.composite', locale, value=f'{record.composite:g}')}")
    if record.ranks:  # imported tiers and editions are text from a file: escaped like model text
        out.append(f"{bullet}{t('venues.record.ranks', locale, ranks=e(rank_text(record.ranks, locale)))}")
    if record.systems:
        basis = e(sep.join(system_label(s, locale) for s in record.systems))
        out.append(f"{bullet}{t('venues.record.basis', locale, systems=basis)}")
    if record.prompt_refs:
        out.append(f"{bullet}{t('venues.record.prompts', locale, refs=', '.join(record.prompt_refs))}")
    return [*out, ""]
