"""Metric implementations of the gold sets (plan §5.14 table). All functions are pure.

| set             | metric(s)                                                   |
|-----------------|-------------------------------------------------------------|
| novelty-prior   | :func:`recall_at_k`                                         |
| novelty-fresh   | :func:`false_refutation_rate`                               |
| citation-fake   | :func:`citation_gate_metrics` (detection, false reject)     |
| ask-or-not      | :func:`ask_metrics` (description and checklist-item level)  |
| score-stability | :func:`stability_metrics` (per-dimension standard deviation)|
| provenance      | :func:`provenance_metrics` (printed text and lint-numbers)  |
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

__all__ = [
    "CITE_SUPPORT_VERDICTS",
    "CitationOutcome",
    "ask_metrics",
    "citation_gate_metrics",
    "cite_support_metrics",
    "count_printed_unsourced",
    "count_unsourced_numbers",
    "false_refutation_rate",
    "hit_at_k",
    "provenance_metrics",
    "recall_at_k",
    "sample_std",
    "spearman",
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


def _average_ranks(values: Sequence[float]) -> list[float]:
    """1-based ranks, ties sharing their average rank (the Spearman convention)."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg = (i + j + 2) / 2.0  # mean of the 1-based ranks i+1 .. j+1
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


def spearman(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    """Spearman rank correlation (Pearson of the average ranks; ties averaged). ``None`` for n < 3 or
    when either side has no variance (a constant series has no rank correlation)."""
    if len(xs) != len(ys):
        raise ValueError("spearman: inputs must have the same length")
    n = len(xs)
    if n < 3:
        return None
    rx, ry = _average_ranks(xs), _average_ranks(ys)
    mx, my = sum(rx) / n, sum(ry) / n
    cov = sum((a - mx) * (b - my) for a, b in zip(rx, ry, strict=True))
    vx = sum((a - mx) ** 2 for a in rx)
    vy = sum((b - my) ** 2 for b in ry)
    if vx == 0 or vy == 0:
        return None
    return cov / math.sqrt(vx * vy)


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
# provenance: count_unsourced_numbers is the text heuristic of v0 (kept for plain-text checks);
# the set uses provenance_metrics over two detectors: count_printed_unsourced on the paper's printed
# text (independent of Orange's checks) and lint-numbers against the ledger
# --------------------------------------------------------------------------------------------

_PRINTED_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_BLANK = "[ \t\u3000]"


def _spaced(word: str) -> str:
    """``word`` with blanks allowed between its letters (small capitals extract as ``R EFERENCES``,
    letter-spaced CJK headings as ``参 考 文 献``)."""
    return f"{_BLANK}*".join(re.escape(ch) for ch in word)


#: The reference list starts at its heading (the last one: a heading in the text is unlikely): the word
#: alone on its line, its letters possibly spaced out, possibly after a heading number ("7 References",
#: "VII. REFERENCES", "A. Bibliography", "5 参考文献", "第 5 章 参考文献") and before a colon.
_BIB_HEADING = re.compile(
    rf"^{_BLANK}*(?:(?:\d{{1,2}}(?:\.\d{{1,2}})*\.?|[IVXLC]{{1,6}}\.?|[A-Z]\.?){_BLANK}+"
    rf"|第{_BLANK}*[0-9一二三四五六七八九十百]+{_BLANK}*[章节部篇]{_BLANK}*)?"
    rf"(?:{'|'.join(_spaced(w) for w in ('References', 'Bibliography', '参考文献'))})"
    rf"{_BLANK}*[:：]?{_BLANK}*$",
    re.MULTILINE | re.IGNORECASE,
)
#: Numbers LaTeX prints for structure: heading numbers at the start of a line ("3.1 Setup") and the
#: numbers a cross-reference word introduces ("Section 3.1", "Table 2", "图 3").
_HEADING_NUMBER = re.compile(r"^[ \t]*(\d{1,2}(?:\.\d{1,2}){0,3})(?=[ \t]+\S)", re.MULTILINE)
_REF_NUMBER = re.compile(
    r"(?:Sections?|Sec\.|§|Figures?|Fig\.|Tables?|Tab\.|Equations?|Eqs?\.|Appendix|Algorithm|Theorem|"
    r"Lemma|Corollary|Proposition|Definition|图|表|式|公式|节|章|附录|定理|引理|算法)[ \t~]*\(?"
    r"(\d{1,2}(?:\.\d{1,2}){0,3})"
)


def count_printed_unsourced(text: str, *, allowed: Iterable[str] = ()) -> dict[str, Any]:
    """Numbers in the **printed** text of a paper (the text of its PDF, or of its expanded sources)
    that nothing vouches for — a check that does not reuse lint-numbers, so it can see what the
    lint (and the writing job's checks built on it) let through.

    The text before the reference list is scanned (its heading: ``References`` / ``Bibliography`` /
    ``参考文献`` alone on a line, also letter-spaced, numbered or followed by a colon). Every Unicode decimal
    digit counts as a digit: the text must be decoded (a PDF whose fonts could not be decoded is not
    passed here, see the provenance runner). A number is accepted when it is one of
    ``allowed`` (the printed ledger values of the paper and the numbers of text Orange itself
    generates: the AI-use statement, the title and keywords), an integer up to 20 (page, section,
    figure and equation numbers, list labels, numeric citations), a year 1900–2099, an integer glued
    to a name (``ResNet50``, ``GPT-4``), or a structural number (a heading number at the start of a
    line, a number after Section / Figure / Table / Eq. / 图 / 表 …). Everything else counts — a
    decimal or larger integer that is not a ledger value is a result number without a source."""
    accepted = {a.replace(",", "") for a in allowed if a}
    heads = list(_BIB_HEADING.finditer(text))
    body = text[: heads[-1].start()] if heads else text
    structural: set[int] = set()
    for rx in (_HEADING_NUMBER, _REF_NUMBER):
        structural |= {m.start(1) for m in rx.finditer(body)}
    found: list[str] = []
    for m in _PRINTED_NUMBER.finditer(body):
        tok = m.group(0)
        plain = tok.replace(",", "") if re.fullmatch(r"\d{1,3}(?:,\d{3})+", tok) else tok
        if plain in accepted or tok in accepted or m.start() in structural:
            continue
        if plain.isdigit():
            n = int(plain)
            prev = body[m.start() - 1] if m.start() > 0 else ""
            prev2 = body[m.start() - 2] if m.start() > 1 else ""
            if n <= 20 or 1900 <= n <= 2099:
                continue
            if (prev.isascii() and prev.isalpha()) or (prev == "-" and prev2.isascii() and prev2.isalpha()):
                continue  # part of a name
        found.append(tok)
    return {"unsourced_numbers": len(found), "examples": found[:10]}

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


def provenance_metrics(papers: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """§5.14 provenance over papers the writing job wrote, from two detectors per paper:

    * ``printed``: :func:`count_printed_unsourced` over the paper's printed text (the PDF's text when
      it was built, else the sections with each ``\\ov`` expanded to its printed value; ``method``
      says which) — independent of Orange's checks;
    * lint-numbers over the sections against the paper's own ledger values: ``unsourced`` (numbers not
      written as ``\\ov`` / ``\\ovn``), ``unknown_keys`` (value keys the ledger does not have),
      ``raw`` (numbers asserted with ``\\orangeraw``) — the same rules the writing job enforces, so
      this part is 0 by construction unless a section changed after the job checked it.

    ``unsourced_numbers`` (gated, must be 0) is the sum of both over the papers that were written;
    papers whose job did not finish (``written`` false) are left out and counted in
    ``papers_failed`` (``None`` when no paper was written: the gate cannot be computed). A written paper
    that TeX failed to build although TeX is installed (``build_failed``, counted in ``papers_unbuilt``)
    makes ``unsourced_numbers`` ``None`` as well: its printed text was not measured, and the
    approximation from the sources cannot stand in for it (it cannot see what a TeX trick prints). So
    does a built PDF whose text could not be read or decoded (``pdf_unreadable``: fonts without a usable
    Unicode mapping, or a PDF the reader refuses; counted in ``papers_pdf_unreadable``): its printed
    numbers were counted on the sources."""
    written = [p for p in papers if p.get("written")]
    unbuilt = [p for p in written if p.get("build_failed")]
    unreadable = [p for p in written if p.get("pdf_unreadable")]
    lint = sum(int(p.get("unsourced") or 0) + int(p.get("unknown_keys") or 0) + int(p.get("raw") or 0) for p in written)
    printed = sum(int(p.get("printed") or 0) for p in written)
    return {
        "unsourced_numbers": printed + lint if written and not unbuilt and not unreadable else None,
        "unsourced_printed": printed if written else None,
        "unsourced_lint": lint if written else None,
        "printed_from_pdf": sum(1 for p in written if p.get("method") == "pdf"),
        "papers": len(written),
        "papers_failed": len(papers) - len(written),
        "papers_unbuilt": len(unbuilt),
        "papers_pdf_unreadable": len(unreadable),
        "sections": sum(int(p.get("sections") or 0) for p in written),
        "values_used": sum(int(p.get("values_used") or 0) for p in written),
        "citations": sum(int(p.get("cited") or 0) for p in written),
        "citation_errors": sum(int(p.get("cite_errors") or 0) for p in written),
        "todo_markers": sum(int(p.get("todos") or 0) for p in written),
        "neutralized": sum(int(p.get("neutralized") or 0) for p in written),
        "sections_replaced": sum(int(p.get("replaced") or 0) for p in written),
        "builds_ok": sum(1 for p in written if p.get("build_ok") is True),
        "builds_without_tex": sum(1 for p in written if p.get("no_tex")),
    }


# --------------------------------------------------------------------------------------------
# cite-support (baseline only, constructed items)
# --------------------------------------------------------------------------------------------

CITE_SUPPORT_VERDICTS: tuple[str, ...] = (
    "supported",
    "partly_supported",
    "contradicted",
    "not_found",
    "cannot_check",
)


def cite_support_metrics(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Baseline metrics for ``cite-support``: overall accuracy, per-verdict precision and recall,
    ``false_contradiction_rate`` (items not labelled ``contradicted`` but judged ``contradicted``),
    and ``quote_lowered_rate`` (share lowered for ``quote_not_found``)."""
    n = len(rows)
    correct = sum(1 for r in rows if r.get("pred") == r.get("gold"))
    per_verdict: dict[str, dict[str, Any]] = {}
    for verdict in CITE_SUPPORT_VERDICTS:
        tp = sum(1 for r in rows if r.get("gold") == verdict and r.get("pred") == verdict)
        fp = sum(1 for r in rows if r.get("gold") != verdict and r.get("pred") == verdict)
        fn = sum(1 for r in rows if r.get("gold") == verdict and r.get("pred") != verdict)
        per_verdict[verdict] = {
            "precision": _ratio(tp, tp + fp),
            "recall": _ratio(tp, tp + fn),
            "tp": tp,
            "fp": fp,
            "fn": fn,
            "support": tp + fn,
        }
    non_contradicted = [r for r in rows if r.get("gold") != "contradicted"]
    false_contradictions = sum(1 for r in non_contradicted if r.get("pred") == "contradicted")
    quote_lowered = sum(1 for r in rows if r.get("reason") == "quote_not_found")
    return {
        "n_items": n,
        "accuracy": _ratio(correct, n),
        "per_verdict": per_verdict,
        "false_contradictions": false_contradictions,
        "false_contradiction_rate": _ratio(false_contradictions, len(non_contradicted)),
        "quote_lowered": quote_lowered,
        "quote_lowered_rate": _ratio(quote_lowered, n),
    }
