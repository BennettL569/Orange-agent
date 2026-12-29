"""The review panel's merge rules (plan §5.12, D11b option B; ``docs/dev/WRITING.md`` part 3). Pure.

Several methods reviewers of different model families answer the same prompt independently; the area
chair only returns groups of their item ids, a decision per group and short texts
(:class:`~orange_core.papers.review_schemas.AreaChairDraft`). Everything a merged item says comes from
the reviewers' own items:

1. each reviewer's items are settled on their own (:func:`settle_reviews`), ids ``R<n>-<k>``;
2. every settled item ends up exactly once, in ``items`` or in ``set_aside``: unknown ids of the area
   chair are ignored, an id used twice counts in its first group, an item in no group is kept on its own;
3. a merged item is its *lead* item (highest severity, then a quote found, then more evidence, then
   reviewer order) with the union of the evidence; the severity is the highest any reviewer of the group
   ended with;
4. a group is set aside only with a reason, and only what a single reviewer raised: a group of
   several reviewers stays at any severity (``overruled``), and so does a single reviewer's major or
   blocker that another reviewer raised too outside the group (:func:`same_passage`; for a blocker an
   item of any severity counts, for a major a major or blocker one);
5. a blocker is never moved out of ``items``: a single reviewer's blocker that would be set aside is
   ``disputed`` (the user settles it). Within one job it is carried into the next round until then
   (:func:`carry`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from orange_core.papers import review as rv
from orange_core.papers.cite_support import quote_long_enough
from orange_core.papers.review_schemas import (
    SEVERITIES,
    AreaChairDraft,
    RaisedItem,
    ReviewItem,
    RigorVerdict,
)

__all__ = ["Merged", "PanelReview", "carry", "merge", "merge_checklist", "needs_chair", "same_passage", "settle_reviews"]

_VERDICTS = ("fail", "unclear", "pass", "not_applicable")  # worst first


@dataclass
class PanelReview:
    """One panel reviewer's answer after Orange's checks."""

    number: int
    status: str
    """``ok`` or ``failed``."""
    model: str | None = None
    error: str | None = None
    prompt_ref: str | None = None
    summary: str = ""
    proposed: int = 0
    items: list[ReviewItem] = field(default_factory=list)
    dropped: list[dict[str, Any]] = field(default_factory=list)
    checklist: list[RigorVerdict] = field(default_factory=list)


@dataclass
class Merged:
    items: list[ReviewItem]
    set_aside: list[ReviewItem]
    stats: dict[str, int]


def settle_reviews(results: Sequence[Mapping[str, Any]], ctx: rv.EvidenceContext) -> list[PanelReview]:
    """``results[i]`` is the call of reviewer ``i + 1``. Each is settled on its own: nothing of one
    reviewer influences another."""
    out = []
    for number, res in enumerate(results, start=1):
        if res.get("error") or not res.get("output"):
            out.append(
                PanelReview(number, "failed", model=res.get("model"), error=(res.get("error") or {}).get("code"))
            )
            continue
        output = res["output"]
        kept, lost = rv.settle_items("methods", output.get("items") or [], ctx)
        out.append(
            PanelReview(
                number,
                "ok",
                model=res.get("model"),
                prompt_ref=res.get("prompt_ref"),
                summary=" ".join(str(output.get("summary") or "").split())[:1500],
                proposed=len(output.get("items") or []),
                items=[i.model_copy(update={"id": f"R{number}-{k}"}) for k, i in enumerate(kept, start=1)],
                dropped=[{**d, "origin": "methods", "reviewer": number} for d in lost],
                checklist=rv.settle_checklist(output.get("checklist") or [], ctx),
            )
        )
    return out


def needs_chair(reviews: Sequence[PanelReview]) -> bool:
    """Whether there is something to merge: two reviewers answered and an item was settled."""
    answered = [x for x in reviews if x.status == "ok"]
    return len(answered) >= 2 and any(x.items for x in answered)


def _rank(severity: str) -> int:
    return SEVERITIES.index(severity)


def _raised(reviewer: int, item: ReviewItem) -> RaisedItem:
    return RaisedItem(
        reviewer=reviewer,
        **item.model_dump(
            include={"id", "severity", "proposed_severity", "downgraded", "section", "quote", "quote_found",
                     "issue", "evidence", "required_change"}
        ),
    )  # fmt: skip


def _line_spans(evidence: Sequence[str]) -> list[tuple[int, int]]:
    spans = []
    for ref in evidence:
        if ref.startswith("line:"):
            lo, _, hi = ref.removeprefix("line:").partition("-")
            spans.append((int(lo), int(hi or lo)))
    return spans


def _same_quote(a: str, b: str) -> bool:
    """Equal quotes, or one containing the other when the shorter is long enough to name a passage."""
    x, y = sorted((rv.squash_quote(a), rv.squash_quote(b)), key=len)
    return bool(x) and (x == y or (x in y and quote_long_enough(x)))


def same_passage(a: ReviewItem | RaisedItem, b: ReviewItem | RaisedItem) -> bool:
    """Whether two items are about the same passage. With both quotes found only the quotes count
    (:func:`_same_quote`). Without that, a shared resolved evidence reference (or overlapping ``line:``
    ranges)."""
    if a.quote_found and b.quote_found:
        return _same_quote(a.quote, b.quote)
    if set(a.evidence) & set(b.evidence):
        return True
    others = _line_spans(b.evidence)
    return any(lo <= end and start <= hi for lo, hi in _line_spans(a.evidence) for start, end in others)


def merge(reviews: Sequence[PanelReview], draft: AreaChairDraft | Mapping[str, Any] | None) -> Merged:
    """The round's methods items from the settled reviews and the area chair's groups (``None``: no
    merge, every item on its own)."""
    if draft is not None and not isinstance(draft, AreaChairDraft):
        draft = AreaChairDraft.model_validate(draft)
    settled = [(x.number, item) for x in reviews for item in x.items]  # reviewer order, then item order
    index = {item.id: k for k, (_n, item) in enumerate(settled)}
    stats = {"ac_unknown": 0, "ac_repeated": 0, "ac_not_covered": 0}
    used: set[str] = set()
    groups: list[tuple[list[int], str, str, str | None]] = []  # members, decision, reason, ac
    agreements: list[str] = []
    for group in draft.groups if draft is not None else []:
        members = []
        for raw in group.items:
            ident = raw.strip().upper()
            if ident not in index:
                stats["ac_unknown"] += 1
            elif ident in used:
                stats["ac_repeated"] += 1
            else:
                used.add(ident)
                members.append(index[ident])
        if members:
            groups.append((members, group.decision, " ".join(group.reason.split()), "kept"))
            agreements.append(" ".join(group.agreement.split()))
    for ident, k in index.items():
        if ident not in used:
            stats["ac_not_covered"] += 1 if draft is not None else 0
            groups.append(([k], "keep", "", "not_covered" if draft is not None else None))
            agreements.append("")

    kept: list[tuple[int, int, ReviewItem]] = []
    aside: list[tuple[int, int, ReviewItem]] = []
    for (members, decision, reason, ac), agreement in zip(groups, agreements, strict=True):
        ordered = sorted(
            members,
            key=lambda k: (_rank(settled[k][1].severity), not settled[k][1].quote_found,
                           -len(settled[k][1].evidence), k),
        )  # fmt: skip
        lead = settled[ordered[0]][1]
        parts = [settled[k][1] for k in ordered]
        update: dict[str, Any] = {
            "section": lead.section or next((p.section for p in parts if p.section), None),
            "evidence": list(dict.fromkeys(e for p in parts for e in p.evidence)),
            "rejected_evidence": list(dict.fromkeys(e for p in parts for e in p.rejected_evidence)),
            "raised": [_raised(*settled[k]) for k in ordered],
            "agreement": agreement,
            "ac": ac,
        }
        out = kept
        if decision == "set_aside":
            reviewers = {settled[k][0] for k in members}
            # another reviewer's item outside the group about the same passage holds a blocker at any
            # severity, a major only when it is serious itself
            holding = {"blocker": SEVERITIES, "major": ("blocker", "major")}.get(lead.severity, ())
            if not reason:
                update |= {"ac": "overruled", "ac_rule": "no_reason"}
            elif len(reviewers) > 1:
                update |= {"ac": "overruled", "ac_rule": "raised_by_others", "ac_reason": reason}
            elif any(
                n not in reviewers and other.severity in holding and any(same_passage(p, other) for p in parts)
                for n, other in settled
            ):
                update |= {"ac": "overruled", "ac_rule": "same_passage", "ac_reason": reason}
            elif lead.severity == "blocker":
                update |= {"ac": "disputed", "ac_reason": reason}
            else:
                update |= {"ac": "set_aside", "ac_reason": reason}
                out = aside
        out.append((_rank(lead.severity), min(members), lead.model_copy(update=update)))

    numbered = 0
    result: list[list[ReviewItem]] = []
    for part in (kept, aside):
        items = []
        for _severity, _first, item in sorted(part, key=lambda x: x[:2]):
            numbered += 1
            items.append(item.model_copy(update={"id": f"M{numbered}"}))
        result.append(items)
    return Merged(result[0], result[1], stats)


def carry(
    previous: Sequence[Mapping[str, Any]], items: Sequence[ReviewItem], quotes: rv.QuoteIndex, first: int
) -> list[ReviewItem]:
    """The disputed blockers of the previous round that the user has not settled (``previous``, each
    with ``carried_from``) as items of this round, ids from ``M<first>``. One that this round has again
    is left to this round's own decision: a merged blocker, or one of its ``raised`` parts, has a found
    quote that is the same passage as the carried item's quote (:func:`_same_quote`), also when that
    quote is gone from the new text. Shared evidence never drops a carried item: a duplicate is visible to
    the user, a lost blocker is not. The quote is looked up in the new text; the old ``line:`` references
    belong to the old PDF and are dropped."""
    blockers = [part for item in items if item.severity == "blocker" for part in (item, *item.raised)]
    out: list[ReviewItem] = []
    for raw in previous:
        old = ReviewItem.model_validate(raw)
        line = quotes.find(old.quote) if old.quote else None
        evidence = [e for e in old.evidence if not e.startswith("line:")]
        if line is not None:
            evidence.append(f"line:{line}")
        item = old.model_copy(
            update={"id": f"M{first + len(out)}", "quote_found": line is not None, "evidence": evidence}
        )
        if not any(other.quote_found and _same_quote(old.quote, other.quote) for other in blockers):
            out.append(item)
    return out


def merge_checklist(reviews: Sequence[PanelReview]) -> list[RigorVerdict]:
    """Per rigor item the worst verdict of the reviewers, with the evidence and note of the first who
    gave it, and every reviewer's own verdict (``by``)."""
    given: dict[str, list[tuple[int, RigorVerdict]]] = {}
    for review in reviews:
        for verdict in review.checklist:
            given.setdefault(verdict.item, []).append((review.number, verdict))
    out = []
    for item in sorted(given):
        worst = min((v for _n, v in given[item]), key=lambda v: _VERDICTS.index(v.verdict))
        out.append(worst.model_copy(update={"by": {str(n): v.verdict for n, v in given[item]}}))
    return out
