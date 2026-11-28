"""Metric implementations of the gold sets (plan §5.14 table). All functions are pure.

| set             | metric(s)                                                   |
|-----------------|-------------------------------------------------------------|
| novelty-prior   | :func:`recall_at_k`                                         |
| novelty-fresh   | :func:`false_refutation_rate`                               |
| citation-fake   | :func:`citation_gate_metrics` (detection, false reject)     |
| ask-or-not      | :func:`ask_metrics` (description and checklist-item level)  |
| score-stability | :func:`stability_metrics` (per-dimension standard deviation)|
| provenance      | :func:`count_unsourced_numbers` (placeholder until M1b)     |
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

__all__ = [
    "CitationOutcome",
    "ask_metrics",
    "citation_gate_metrics",
    "count_unsourced_numbers",
    "false_refutation_rate",
    "hit_at_k",
    "recall_at_k",
    "sample_std",
    "stability_metrics",
]


def _ratio(num: int, den: int) -> float | None:
    return None if den == 0 else num / den


# --------------------------------------------------------------------------------------------
# novelty-prior: recall@k
# --------------------------------------------------------------------------------------------


def hit_at_k(ranked: Sequence[Iterable[str]], gold: Iterable[str], k: int = 10) -> int | None:
    """1-based rank of the first of the top-``k`` results whose key set meets ``gold``, else ``None``.

    ``ranked`` is the result list, each entry the set of keys (aliases) of one work."""
    wanted = set(gold)
    for rank, keys in enumerate(ranked[:k], start=1):
        if wanted & set(keys):
            return rank
    return None


def recall_at_k(ranks: Sequence[int | None], k: int = 10) -> float | None:
    """Share of queries whose gold item was found at rank ≤ ``k`` (``None`` for no queries)."""
    return _ratio(sum(1 for r in ranks if r is not None and r <= k), len(ranks))


# --------------------------------------------------------------------------------------------
# novelty-fresh: false refutation
# --------------------------------------------------------------------------------------------


def false_refutation_rate(refuted: Sequence[bool]) -> float | None:
    """Share of genuinely new ideas judged "already refuted" (N = 0 with a ``refuted_by`` work)."""
    return _ratio(sum(1 for r in refuted if r), len(refuted))


# --------------------------------------------------------------------------------------------
# citation-fake
# --------------------------------------------------------------------------------------------

#: Issue codes that say something about the reference itself (as opposed to the run).
SUBSTANTIVE_CODES = frozenset(
    {
        "insufficient_input",
        "invalid_identifier",
        "not_found",
        "identifier_conflict",
        "title_mismatch",
        "author_mismatch",
        "year_mismatch",
        "retracted",
    }
)


@dataclass(frozen=True)
class CitationOutcome:
    """What the citation gate said about one labelled reference."""

    label: str  # "real" | "fake"
    verified: bool
    blocking_codes: tuple[str, ...] = ()

    @property
    def inconclusive(self) -> bool:
        """Rejected only for run-level reasons (source error, offline miss, retraction status
        unknown because a service failed): says nothing about the reference."""
        return not self.verified and not (set(self.blocking_codes) & SUBSTANTIVE_CODES)


def citation_gate_metrics(outcomes: Sequence[CitationOutcome]) -> dict[str, Any]:
    """Detection rate of fakes and false-reject rate of real references.

    Conservative counting: an inconclusive rejection of a fake is **not** a detection, and an
    inconclusive rejection of a real reference **is** a false reject (the gate must hold on a clean
    run; ``inconclusive`` is reported so a flaky run can be told apart from a real regression)."""
    fakes = [o for o in outcomes if o.label == "fake"]
    reals = [o for o in outcomes if o.label == "real"]
    detected = [o for o in fakes if not o.verified and not o.inconclusive]
    rejected = [o for o in reals if not o.verified]
    return {
        "n_fake": len(fakes),
        "n_real": len(reals),
        "detected": len(detected),
        "false_rejects": len(rejected),
        "detection_rate": _ratio(len(detected), len(fakes)),
        "false_reject_rate": _ratio(len(rejected), len(reals)),
        "inconclusive": sum(1 for o in outcomes if o.inconclusive),
    }


# --------------------------------------------------------------------------------------------
# ask-or-not
# --------------------------------------------------------------------------------------------


def _prf(tp: int, fp: int, fn: int) -> dict[str, float | None]:
    p = _ratio(tp, tp + fp)
    r = _ratio(tp, tp + fn)
    f1 = None if p is None or r is None or (p + r) == 0 else 2 * p * r / (p + r)
    return {"precision": p, "recall": r, "f1": f1}


def ask_metrics(
    gold_missing: Sequence[Iterable[str]],
    asked: Sequence[bool],
    predicted_missing: Sequence[Iterable[str] | None],
) -> dict[str, Any]:
    """ "该问时问了、不该问时没问" (plan §5.14).

    Description level: positive = the description is under-specified (≥ 1 missing item); predicted
    positive = the system asked something (a clarification question, a scope question for a coarse
    direction, or a free-form note). ``ask_recall`` is the gated number.

    Item level: one decision per (description, checklist item); positive = the item is missing.
    ``predicted_missing`` is ``None`` when the system asked without naming items (counts as no item
    predictions)."""
    if not (len(gold_missing) == len(asked) == len(predicted_missing)):
        raise ValueError("ask_metrics: inputs must have the same length")
    tp = fp = fn = tn = 0
    itp = ifp = ifn = 0
    for gold, did_ask, pred in zip(gold_missing, asked, predicted_missing, strict=True):
        g = set(gold)
        should = bool(g)
        if should and did_ask:
            tp += 1
        elif should:
            fn += 1
        elif did_ask:
            fp += 1
        else:
            tn += 1
        p = set(pred) if pred is not None else set()
        itp += len(g & p)
        ifp += len(p - g)
        ifn += len(g - p)
    desc = _prf(tp, fp, fn)
    items = _prf(itp, ifp, ifn)
    return {
        "ask_recall": desc["recall"],
        "ask_precision": desc["precision"],
        "ask_f1": desc["f1"],
        "no_ask_specificity": _ratio(tn, tn + fp),
        "confusion": {"tp": tp, "fp": fp, "fn": fn, "tn": tn},
        "item_recall": items["recall"],
        "item_precision": items["precision"],
        "item_f1": items["f1"],
        "item_confusion": {"tp": itp, "fp": ifp, "fn": ifn},
    }


# --------------------------------------------------------------------------------------------
# score-stability
# --------------------------------------------------------------------------------------------


def sample_std(values: Sequence[float]) -> float | None:
    """Sample standard deviation (n − 1 in the denominator); ``None`` for fewer than 2 values."""
    if len(values) < 2:
        return None
    mean = sum(values) / len(values)
    return math.sqrt(sum((v - mean) ** 2 for v in values) / (len(values) - 1))


def stability_metrics(
    per_card: Mapping[str, Sequence[Mapping[str, float]]],
    dims: Sequence[str] = ("N", "S", "F", "V", "C"),
    *,
    expected: int | None = None,
) -> dict[str, Any]:
    """Per-dimension standard deviation of the scores one card gets across a factor (its wordings, or
    the judges of the panel).

    ``per_card``: card id → one score dict per level of the factor (``{}`` for a level that could not
    be scored). ``expected``: the number of levels a complete card has; a card with fewer scored
    levels for a dimension gets no std for it and is listed in ``incomplete``.

    Returns, per dimension: ``max_std`` — the largest per-card std, the gated number (``None`` when
    any card is incomplete or there are no cards: an unscored card cannot pass a per-point gate);
    ``mean_std`` over the complete cards (informational); ``cards_over_0.7``; ``n_cards``. Plus the
    per-card values and the incomplete card ids."""
    by_dim: dict[str, list[float]] = {d: [] for d in dims}
    missing: dict[str, int] = {d: 0 for d in dims}
    cards: dict[str, dict[str, float | None]] = {}
    incomplete: list[str] = []
    for card_id, scores in per_card.items():
        row: dict[str, float | None] = {}
        for d in dims:
            vals = [float(s[d]) for s in scores if d in s and s[d] is not None]
            sd = sample_std(vals) if expected is None or len(vals) >= expected else None
            row[d] = None if sd is None else round(sd, 4)
            if sd is None:
                missing[d] += 1
                if card_id not in incomplete:
                    incomplete.append(card_id)
            else:
                by_dim[d].append(sd)
        cards[card_id] = row
    summary = {}
    for d, sds in by_dim.items():
        summary[d] = {
            "mean_std": None if not sds else round(sum(sds) / len(sds), 4),
            "max_std": None if not sds or missing[d] else round(max(sds), 4),
            "cards_over_0.7": sum(1 for s in sds if s > 0.7),
            "n_cards": len(sds),
        }
    return {"per_dimension": summary, "per_card": cards, "incomplete": incomplete}


# --------------------------------------------------------------------------------------------
# provenance (placeholder until M1b: paper writing does not exist yet)
# --------------------------------------------------------------------------------------------

_NUMBER = re.compile(r"(?<![A-Za-z0-9_.])[-+]?\d+(?:[.,]\d+)?(?:\s?%|x|×)?(?![A-Za-z0-9_])")
_SOURCE_MARK = re.compile(r"\\cite[pt]?\{[^}]+\}|\[@[^\]]+\]|\[(?:ev|run|doi|arxiv):[^\]]+\]|\\ref\{[^}]+\}")
#: Sentence ends, except after common abbreviations ("et al.", "Fig. 3", "Eq. 2", "e.g.", "i.e.").
_SENTENCE = re.compile(
    r"(?<!\bal\.)(?<!\bFig\.)(?<!\bfig\.)(?<!\bEq\.)(?<!\beq\.)(?<!\be\.g\.)(?<!\bi\.e\.)"
    r"(?<!\bvs\.)(?<!\bNo\.)(?<=[.!?。！？])\s+"
)
_YEAR = r"(?:19|20)\d{2}"
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
#: A 4-digit number counts as a year only in a year context ("batch size 2048" is a number).
_YEAR_CONTEXT = re.compile(
    rf"\b(?:in|since|until|till|before|after|during|circa)\s+(?:(?:early|late|mid)[\s-]+)?{_YEAR}\b"
    rf"(?:\s*(?:-|–|to)\s*{_YEAR}\b)?"  # in 2019, since 2019, in 2019-2021
    rf"|\b{_MONTH}\s+(?:\d{{1,2}},?\s+)?{_YEAR}\b"  # March 2021, Mar. 3, 2021
    rf"|\((?:[^()\d]*?,\s*)?{_YEAR}[a-z]?(?:\s*[-–]\s*{_YEAR})?\)"  # (2019), (Smith et al., 2019a)
    rf"|\bet al\.?,?\s+{_YEAR}[a-z]?\b"  # Smith et al. 2019
    rf"|{_YEAR}\s*年",  # 2019 年
    re.IGNORECASE,
)
_IGNORED = re.compile(r"\b(?:Table|Fig\.?|Figure|Section|Eq\.?|表|图)\s*\d+", re.IGNORECASE)


def count_unsourced_numbers(text: str) -> dict[str, Any]:
    """Numbers in sentences that carry no source mark (``\\cite{}``, ``[@key]``, ``[ev:…]``,
    ``[run:…]``, ``[doi:…]``, ``\\ref{}``). Years in a year context ("in 2019", "March 2021",
    "(Smith et al., 2019)", "2019 年") and "Table 2" / "Fig. 3" style references are ignored; a bare
    4-digit number ("batch size 2048", "2000 GPU-hours") counts. Placeholder of the M1b provenance check
    (plan §5.10 evidence ledger): the real check will resolve each number against the run ledger
    instead of looking for a mark."""
    unsourced: list[str] = []
    for sentence in _SENTENCE.split(text):
        if _SOURCE_MARK.search(sentence):
            continue
        cleaned = _IGNORED.sub(" ", _YEAR_CONTEXT.sub(" ", _SOURCE_MARK.sub(" ", sentence)))
        unsourced.extend(m.group(0).strip() for m in _NUMBER.finditer(cleaned))
    return {"unsourced_numbers": len(unsourced), "examples": unsourced[:10]}
