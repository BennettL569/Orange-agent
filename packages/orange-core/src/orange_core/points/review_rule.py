"""Deterministic rules for reasoning reviews. Only the reviewer and checker supply judgements."""

from __future__ import annotations

import unicodedata
from collections.abc import Collection, Mapping, Sequence
from typing import Any

from orange_core.literature.identifiers import match_key
from orange_core.literature.queries import mainly_cjk
from orange_core.points.model import DefectCheck, ReasoningCheck, ReviewCounterexample, ReviewDefect
from orange_core.prompts import fence

RULE = "defects-1"
MAX_CLAIMS_PER_CHECK = 5
MIN_PROOF_CHARS = 40
MIN_PROOF_CHARS_CJK = 20
FATAL_KINDS = frozenset({"premise_contradicted", "already_done", "test_cannot_tell", "true_by_construction"})
FIXABLE_KINDS = frozenset(
    {"experiment", "control", "definition", "threshold", "sample", "wording", "citation", "other"}
)

_QUOTES = str.maketrans("“”‘’「」", '""\'\'""')


def defect_kind(severity: str, kind: str) -> str:
    """Keep unknown kinds reviewable without allowing them to change a claim's severity."""
    kinds = FATAL_KINDS if severity == "fatal" else FIXABLE_KINDS
    return kind if kind in kinds else "other"


def _normal(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().translate(_QUOTES).split())


def _quoted(quote: str, work: Mapping[str, Any]) -> bool:
    text = _normal(quote).removesuffix("...").rstrip()
    minimum = 6 if mainly_cjk(text, share=0.5) else 12
    source = f"{work.get('title') or ''} {work.get('abstract') or ''}"
    return len(text) >= minimum and text in _normal(source)


def _defect(
    family: str, raw: Mapping[str, Any], works: Mapping[str, Mapping], *, note: str = ""
) -> ReviewDefect:
    severity = raw.get("severity", "fixable")
    kind = defect_kind(severity, raw.get("kind", "other"))
    key = match_key(raw.get("work_key", ""), works)
    defect = ReviewDefect(
        id="",
        severity=severity,
        kind=kind,
        statement=raw["statement"],
        raised_by=[family],
        proof=raw.get("proof", "").strip(),
        repair=raw.get("repair", "").strip(),
        work_key=key or "",
        quote=raw.get("quote", ""),
        note=note,
        state="todo",
    )
    if severity == "fixable":
        if not defect.repair and not note:
            defect.note = "no_repair"
        return defect
    minimum = MIN_PROOF_CHARS_CJK if mainly_cjk(defect.proof, share=0.5) else MIN_PROOF_CHARS
    if len(defect.proof) < minimum:
        defect.note = "no_proof"
    elif kind == "already_done" and not key:
        defect.note = "work_not_listed"
    elif kind == "already_done" and not _quoted(defect.quote, works[key]):
        defect.note = "quote_not_found"
    else:
        defect.state = "undecided"
        if kind == "premise_contradicted" and (raw.get("work_key") or defect.quote):
            if not key or not _quoted(defect.quote, works[key]):
                defect.work_key = defect.quote = ""
                defect.note = "source_removed"
    return defect


def _review(family: str, answer: Mapping, works: Mapping[str, Mapping]) -> list[ReviewDefect]:
    defects = [_defect(family, d, works) for d in answer.get("defects", [])]
    # Test the original list once, so one generated claim never hides another case.
    premise = any(d.kind == "premise_contradicted" and d.state == "undecided" for d in defects)
    scoped = any(d.kind in {"premise_contradicted", "wording", "definition"} for d in defects)
    for example in answer.get("counterexamples", []):
        case = example["case"]
        if example["effect"] == "defeats" and not premise:
            row = {"severity": "fatal", "kind": "premise_contradicted", "statement": case, "proof": case}
        elif example["effect"] == "narrows" and not scoped:
            row = {"kind": "wording", "statement": case}
        else:
            continue
        defects.append(_defect(family, row, works, note="from_counterexample"))
    return defects


def collect_defects(answers: Sequence[tuple[str, Mapping]], works: Sequence[Mapping]) -> list[ReviewDefect]:
    """Validate before combining families. Only independently supported work claims can stand directly."""
    sources = {w["key"]: w for w in works}
    rows = [d for family, answer in answers for d in _review(family, answer, sources)]
    # Resolve independently cited works before merging statements. A downgraded or
    # repeated citation by the same family cannot confirm another claim.
    work_families: dict[str, list[str]] = {}
    for d in rows:
        if d.kind == "already_done" and d.state == "undecided":
            families = work_families.setdefault(d.work_key, [])
            if d.raised_by[0] not in families:
                families.append(d.raised_by[0])

    confirmed: set[str] = set()
    by_statement: dict[str, ReviewDefect] = {}
    for d in rows:
        if d.state == "undecided" and d.kind == "already_done" and len(work_families[d.work_key]) > 1:
            if d.work_key in confirmed:
                continue
            confirmed.add(d.work_key)
            d.state, d.note = "fatal", "raised_by_two"
            d.raised_by = work_families[d.work_key]
        # Keep the strongest claim and its actual raiser first, even if an earlier
        # reviewer called the same fault fixable.
        statement = _normal(d.statement)
        if old := by_statement.get(statement):
            # A concrete repair is useful even if the stronger claim did not give one.
            if _order(old) <= _order(d):
                d, old = old, d
            d.raised_by = list(dict.fromkeys(d.raised_by + old.raised_by))
            if not d.repair and old.repair:
                d.repair = old.repair
                if d.note == "no_repair":
                    d.note = ""
        by_statement[statement] = d
    return [d.model_copy(update={"id": f"D{i}"}) for i, d in enumerate(by_statement.values(), 1)]


def claims_of(defects: Sequence[ReviewDefect], family: str) -> list[ReviewDefect]:
    """Batch each accepted claim with the first raiser's other claims."""
    pending = [
        d for d in defects if d.state == "undecided" and d.check is None and d.raised_by[0] == family
    ]
    return pending[:MAX_CLAIMS_PER_CHECK]


def pick_checker(
    panel: Sequence[Mapping], raiser: str, authors: Collection[str], *, co_raisers: Collection[str] = ()
) -> Mapping | None:
    """Prefer a family outside the claim, then a non-author, preserving panel order."""
    others = [m for m in panel if m["family"] and m["family"] != raiser]
    return min(others, key=lambda m: (m["family"] in co_raisers, m["family"] in authors), default=None)


def claims_text(claims: Sequence[ReviewDefect]) -> str:
    """Only proof and source material go to the checker, never attribution."""
    lines = []
    for n, d in enumerate(claims, 1):
        lines.extend([f"{n}. [{fence(d.kind)}] {fence(d.statement)}", f"Proof: {fence(d.proof)}"])
        if d.work_key:
            lines.append(f"Work: {fence(d.work_key)}")
        if d.quote:
            lines.append(f"Quote: {fence(d.quote)}")
    return "\n".join(lines)


def apply_check(
    defects: Sequence[ReviewDefect],
    claims: Sequence[ReviewDefect],
    output: Mapping | None,
    *,
    model: str,
    family: str,
) -> list[ReviewDefect]:
    """Attach the answers by number, leaving unrelated batches untouched."""
    checked = {}
    for n, claim in enumerate(claims, 1):
        answers = [a for a in output.get("answers", []) if a.get("n") == n] if output is not None else []
        answer = answers[0] if answers else {}
        verdict = answer.get("verdict", "cannot_tell")
        reasoning = answer.get("reasoning", "").strip()
        repair = answer.get("repair", "").strip()
        if output is None:
            verdict = "failed"
        elif (
            any(a != answer for a in answers)
            or len(reasoning) < 10
            or (verdict == "repairable" and not repair)
        ):
            verdict = "cannot_tell"
        check = DefectCheck(model=model, family=family, verdict=verdict, reasoning=reasoning, repair=repair)
        state = {"holds": "fatal", "does_not_hold": "todo", "repairable": "todo"}.get(verdict, "undecided")
        checked[claim.id] = claim.model_copy(update={"check": check, "state": state})
    return [checked.get(d.id, d) for d in defects]


def _order(defect: ReviewDefect) -> tuple[int, bool]:
    return ({"fatal": 0, "undecided": 1, "todo": 2}[defect.state], defect.severity != "fatal")


def finish_check(
    defects: Sequence[ReviewDefect], counterexamples: Sequence[ReviewCounterexample]
) -> ReasoningCheck:
    """Assign stable display ids only after the outcome of every batch is known."""
    ordered = []
    for n, d in enumerate(sorted(defects, key=_order), 1):
        item = d.model_copy(update={"id": f"D{n}"})
        if item.state == "undecided" and item.check is None:
            item.note = "over_limit"
        ordered.append(item)
    states = {d.state for d in ordered}
    outcome = "failed" if "fatal" in states else "undecided" if "undecided" in states else "passed"
    return ReasoningCheck(rule=RULE, outcome=outcome, defects=ordered, counterexamples=list(counterexamples))


def review_passed(check: ReasoningCheck, family: str) -> bool:
    return not any(d.state != "todo" and family in d.raised_by for d in check.defects)
