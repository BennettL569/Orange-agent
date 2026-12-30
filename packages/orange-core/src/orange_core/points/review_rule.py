"""Deterministic rules for reasoning reviews. Only the reviewer and checker supply judgements."""

from __future__ import annotations

import html
import re
import unicodedata
from collections.abc import Collection, Mapping, Sequence
from typing import Any

from orange_core.literature.identifiers import match_key
from orange_core.literature.queries import mainly_cjk
from orange_core.points.model import DefectCheck, ReasoningCheck, ReviewCounterexample, ReviewDefect
from orange_core.prompts import fence

RULE = "defects-1"
# Room for the three fatal defects the prompt asks for and the reviewer's counterexamples.
MAX_CLAIMS_PER_CHECK = 8
MIN_PROOF_CHARS = 40
MIN_PROOF_CHARS_CJK = 20
FATAL_KINDS = frozenset({"premise_contradicted", "already_done", "test_cannot_tell", "true_by_construction"})
FIXABLE_KINDS = frozenset(
    {"experiment", "control", "definition", "threshold", "sample", "wording", "citation", "other"}
)

_SIGNS = str.maketrans(dict.fromkeys("“”‘’'「」『』«»`", '"') | dict.fromkeys("‐‑‒–—―−", "-"))
_MARKUP = re.compile(r"[<‹]/?[A-Za-z_][^<>‹›]*[>›]")  # not "x < n and k > 0"


def defect_kind(severity: str, kind: str) -> str:
    """Keep unknown kinds reviewable without allowing them to change a claim's severity."""
    kinds = FATAL_KINDS if severity == "fatal" else FIXABLE_KINDS
    return kind if kind in kinds else "other"


def _normal(text: str) -> str:
    """One sign for every quotation mark and dash, no soft hyphens, zero-width or direction marks."""
    text = "".join(c for c in unicodedata.normalize("NFKC", text) if unicodedata.category(c) != "Cf")
    return " ".join(text.casefold().translate(_SIGNS).split())


def source_key(raw: str, works: Collection[str]) -> str | None:
    """The listed key that ``raw`` names, also with the brackets of the works list around it."""
    raw = raw.strip()
    return match_key(raw, works) or match_key(raw.strip("[]【】\"'`“”.,; "), works)


def quoted(quote: str, work: Mapping[str, Any]) -> bool:
    """Whether ``quote`` stands in the title or abstract, whatever marks were put around it. The reviewer
    saw the source through ``fence`` and may leave its markup out, so both readings are compared, without
    spaces and quotation marks: ``<p>`` and a dash are written with or without a space, a quotation
    inside the sentence with or without its marks."""
    source = html.unescape(f"{work.get('title') or ''} {work.get('abstract') or ''}")
    quote = html.unescape(quote)
    pairs = [
        (" ".join(_normal(read(quote)).replace('"', "").split()).strip(".,;:!?。、 "), _normal(read(source)))
        for read in (lambda text: _MARKUP.sub("", text), fence)
    ]
    words = pairs[0][0]  # markup and quotation marks prove nothing, so they do not count
    if len(words) < (6 if mainly_cjk(words, share=0.5) else 12):
        return False
    return any(text.replace(" ", "") in re.sub('[ "]', "", there) for text, there in pairs)


def _written_out(proof: str) -> bool:
    return len(proof) >= (MIN_PROOF_CHARS_CJK if mainly_cjk(proof, share=0.5) else MIN_PROOF_CHARS)


def _defect(
    family: str, raw: Mapping[str, Any], works: Mapping[str, Mapping], *, note: str = "", example: bool = False
) -> ReviewDefect:
    """One claim of a reviewer. A sentence found in a listed work is a proof, and so is a counterexample
    (``example``), however short; any other claim called fatal has to be written out."""
    severity = raw.get("severity", "fixable")
    kind = defect_kind(severity, raw.get("kind", "other"))
    key = source_key(raw.get("work_key", ""), works)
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
    sourced = bool(key) and quoted(defect.quote, works[key])
    if kind == "already_done" and not sourced:
        defect.note = "quote_not_found" if key else "work_not_listed"
    elif not (sourced or example or _written_out(defect.proof)):
        defect.note = "no_proof"
    else:
        defect.state = "undecided"
        if kind == "premise_contradicted" and not sourced and (raw.get("work_key") or defect.quote):
            defect.work_key = defect.quote = ""
            defect.note = "source_removed"
    return defect


def _carries(claim: Mapping[str, Any], case: str) -> bool:
    """Whether the words of the case stand in the claim."""
    text = re.escape(_normal(case).strip('".,;。 '))
    whole = re.compile(rf"(?<![0-9a-z.]){text}(?!\.?[0-9a-z])")
    return any(whole.search(_normal(claim.get(field) or "")) for field in ("statement", "proof"))


def _covers(claim: Mapping[str, Any], case: str) -> bool:
    """Whether checking the claim checks the case: it is the case, or it contains one that is written
    out. A few words prove nothing ("empty graph" stands in "non-empty graph"), and when in doubt the
    case is sent: a repeated one costs a few lines in the same call, a hidden one passes unseen."""
    same = _normal(case).strip('".,;。 ')
    if any(_normal(claim.get(field) or "").strip('".,;。 ') == same for field in ("statement", "proof")):
        return True
    return _written_out(case.strip()) and _carries(claim, case)


def _absorbs(kept: ReviewDefect, other: ReviewDefect) -> bool:
    """Whether ``other``, worded like ``kept``, says nothing more than its repair. With another source,
    proof or kind it keeps its own entry; the kind of a fix says nothing against a fatal claim."""
    if other.kind != kept.kind and other.severity == kept.severity:
        return False
    pairs = ((getattr(other, f), getattr(kept, f)) for f in ("proof", "work_key", "quote"))
    return all(not theirs or _normal(theirs) == _normal(ours) for theirs, ours in pairs)


def _add_source(kept: ReviewDefect, other: ReviewDefect) -> None:
    """Keep what a second family wrote about the work both of them found."""
    known = _normal(f"{kept.statement} {kept.proof}")
    extra = [text for text in (other.statement, other.proof) if _normal(text) not in known]
    kept.proof = "\n\n".join(filter(None, [kept.proof, *extra]))
    if _normal(other.quote) not in _normal(kept.quote):
        kept.quote = f"{kept.quote}\n{other.quote}"


def _review(family: str, answer: Mapping, works: Mapping[str, Mapping]) -> list[ReviewDefect]:
    examples = answer.get("counterexamples", [])
    # A case has to say something: a lone dash or bracket is none.
    defeats = [e["case"] for e in examples if e["effect"] == "defeats" and any(map(str.isalnum, e["case"]))]
    raw = answer.get("defects", [])
    defects = [_defect(family, d, works, example=any(_carries(d, case) for case in defeats)) for d in raw]
    # Only the reviewer's own claims cover a case, so one generated claim never hides another.
    claims = [d.model_dump() for d in defects if d.state == "undecided"]
    scoped = any(d.kind in {"premise_contradicted", "wording", "definition"} for d in defects)
    for example in examples:
        case = example["case"]
        if example["effect"] == "defeats" and case in defeats and not any(_covers(claim, case) for claim in claims):
            row = {"severity": "fatal", "kind": "premise_contradicted", "statement": case, "proof": case}
        elif example["effect"] == "narrows" and not scoped:
            row = {"kind": "wording", "statement": case}
        else:
            continue
        defects.append(_defect(family, row, works, note="from_counterexample", example=True))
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

    confirmed: dict[str, ReviewDefect] = {}
    entries: list[ReviewDefect] = []
    for d in rows:
        if d.state == "undecided" and d.kind == "already_done" and len(work_families[d.work_key]) > 1:
            if d.work_key in confirmed:
                _add_source(confirmed[d.work_key], d)
                continue
            confirmed[d.work_key] = d
            d.state, d.note = "fatal", "raised_by_two"
            d.raised_by = work_families[d.work_key]
        # Keep the strongest claim and its actual raiser first, even if an earlier
        # reviewer called the same fault fixable.
        for i, old in enumerate(entries):
            if _normal(old.statement) != _normal(d.statement):
                continue
            pairs = ((k, o) for k, o in ((old, d), (d, old)) if _order(k) <= _order(o) and _absorbs(k, o))
            kept, other = next(pairs, (None, None))
            if kept is None or other is None:
                continue
            kept.raised_by = list(dict.fromkeys(kept.raised_by + other.raised_by))
            # A concrete repair is useful even if the stronger claim gave none or another one.
            if other.repair and _normal(other.repair) not in _normal(kept.repair):
                kept.repair = f"{kept.repair} / {other.repair}" if kept.repair else other.repair
                if kept.note == "no_repair":
                    kept.note = ""
            entries[i] = kept
            break
        else:
            entries.append(d)
    return [d.model_copy(update={"id": f"D{i}"}) for i, d in enumerate(entries, 1)]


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
    """Only proof and source material go to the checker, never attribution. Every line of a claim's own
    text starts with ``|``, so a numbered step or a copied heading never looks like another claim."""
    blocks = []
    for n, d in enumerate(claims, 1):
        lines = [f"Claim {n} of {len(claims)} ({fence(d.kind)})"]
        for label, text in (
            ("Statement", d.statement), ("Proof", d.proof), ("Work", d.work_key), ("Quote", d.quote)
        ):
            if text:
                lines += [f"{label}:", *(f"| {line}" for line in fence(text).splitlines())]
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def apply_check(
    defects: Sequence[ReviewDefect],
    claims: Sequence[ReviewDefect],
    output: Mapping | None,
    *,
    model: str,
    family: str,
) -> list[ReviewDefect]:
    """Attach the answers by number, leaving unrelated batches untouched. A number that no claim has
    means that the checker counted differently, so none of its answers can be assigned."""
    checked = {}
    given = output.get("answers", []) if output is not None else []
    if any(a.get("n") not in range(1, len(claims) + 1) for a in given):
        given = []
    for n, claim in enumerate(claims, 1):
        answers = [a for a in given if a.get("n") == n]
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
