"""Durable pipelines of the exploration engine (docs/dev/EXPLORE-PIPELINE.md).

``analyze_direction_pipeline``, ``scan_pipeline``, ``explore_pipeline`` and ``verify_pipeline`` are
plain ``async`` functions over a :class:`~orange_core.jobs.JobContext`. **Flow is deterministic code;
only judgments are LLM calls** (plan §3 principle 2). Determinism rules (ARCHITECTURE.md §6):

* every side effect or read of mutable state (LLM calls, literature lookups, event writes, file
  writes, budget / control / question reads) happens inside ``await ctx.step(name, fn, ...)``;
* step results are JSON-safe dicts / lists; the pipeline only branches on step results, ``ctx.now()``
  and answers from ``ctx.wait_for_answer``;
* parallel work is one ``asyncio.gather`` over *single* steps created in a fixed order (explorers,
  literature lookups, critics, judges, reasoning verifiers) — never over multi-step coroutines;
* every event write passes an idempotency key ``<job>:a<attempt>:<step>[:<item>]`` (``attempt`` =
  number of resumes of the job), so a step that runs twice writes once and a resumed job never
  collides with an earlier attempt.

Step names are unique within one run (they embed the round, the point id and the item index), so a
recorded run can be replayed step by step.
"""

from __future__ import annotations

import asyncio
import heapq
import json
import logging
import math
import re
import unicodedata
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, TypeVar

from pydantic import BaseModel
from rapidfuzz import fuzz

from orange_core.budget.events import LiteratureUseData
from orange_core.budget.meter import in_durable_job, request_metering
from orange_core.clock import utcnow
from orange_core.errors import BudgetExceeded, OrangeError, PriceUnknown
from orange_core.events import Actor, Event, NewEvent
from orange_core.explore import events as xev
from orange_core.explore.contracts import (
    AnalyzeParams,
    AnalyzeResult,
    AssessParams,
    AssessResult,
    ExploreParams,
    ExploreResult,
    RescoreParams,
    RescoreResult,
    ScanParams,
    ScanResult,
    VerifyParams,
    VerifyResult,
)
from orange_core.explore.direction import CHECKLIST_ITEMS, sha256_text
from orange_core.explore.jobs import ACTIVE_STATES, allowed_transition
from orange_core.explore.judgement import plain_line, researcher_notes
from orange_core.explore.reasoning_review import ReviewCall, ReviewInputs, review_by_reasoning
from orange_core.explore.references import (
    PdfCache,
    ResolvedReferences,
    closest_from_references,
    merge_references,
    pending_references,
    reference_context,
    references_prompt_text,
    resolve_references,
)
from orange_core.explore.report import MY_REASONS, finding_text, render_explore_report, report_relpath
from orange_core.explore.rescore import RESCORE_STAGE, rescore_plan
from orange_core.explore.schemas import (
    MAX_CARDS_PER_EXPLORER,
    CompletedCard,
    DirectionAnalysis,
    ExplorerCards,
    JudgeScores,
    NoveltyScreen,
    ReasoningVerdict,
    RevisedCard,
    ScanSynthesis,
    SearchTerms,
)
from orange_core.explore.services import ExploreServices
from orange_core.i18n import normalize_locale, t
from orange_core.jobs import JobCancelled, JobContext, JobKind, JobPaused, JobState
from orange_core.literature import (
    LiteratureCalls,
    LiteratureError,
    Work,
    build_queries,
    cheap_novelty_candidates,
    count_literature_calls,
    query_signature,
)
from orange_core.literature.errors import LookupUnsupported
from orange_core.literature.identifiers import match_key, quoted_keys
from orange_core.literature.keywords import extract_keywords, normalize_query
from orange_core.literature.queries import NoveltyCandidates, any_query, contains_cjk, mainly_cjk
from orange_core.literature.rerank import query_vocabulary
from orange_core.points import (
    Action,
    InvalidTransition,
    PointFlag,
    PointReviseRefused,
    PointRevision,
    PointStatus,
    ReasoningCheck,
    ReasoningReview,
    ResearchPoint,
    RevisionChange,
    card_digest,
    check_outdated,
    edit_undone,
    open_fixes,
    review_rule,
    revision_pending,
)
from orange_core.points.events import project_point
from orange_core.points.evidence import assessment_evidence
from orange_core.points.model import EDITED_AFTER_VERIFICATION, REVERIFIABLE, RatingAnswer
from orange_core.points.ratings import my_rating
from orange_core.points.scoring import (
    ANCHORS,
    RUBRIC_VERSION,
    classify_verification,
    is_legacy,
    passes_pre_gates,
    passes_ranking_gates,
    pre_gate_failures,
)
from orange_core.points.service import single_line
from orange_core.points.states import QUEUEABLE_STATUSES
from orange_core.prompts import fence
from orange_core.runtime_api import (
    AgentCall,
    AgentResult,
    AgentTimeout,
    ModelRef,
    ModelUnavailable,
    NeedsInput,
    RuntimeFailure,
    SourcedAssumption,
)
from orange_core.shared_types import Dimension, EvidenceType, Origin, RigorItem, VerdictLevel, WorkRef

__all__ = [
    "ACTIVITY_KEYS",
    "CARD_PER_QUERY",
    "CARD_WORKS",
    "DEDUPE_THRESHOLD",
    "KNOWN_PERSPECTIVES",
    "METERED_SEARCHES",
    "NON_PERSPECTIVE_EXPLORERS",
    "PROGRESS_PHASES",
    "SAME_WORDS_THRESHOLD",
    "VERIFY_QUERIES",
    "VERIFY_WORKS",
    "LlmSpec",
    "analyze_direction_pipeline",
    "assess_pipeline",
    "card_text",
    "common_settings",
    "dedupe_cards",
    "expansion_queries",
    "explore_pipeline",
    "idea_fields",
    "idea_vocabulary",
    "lookup_failed",
    "n_anchors",
    "new_works",
    "novelty_lookup",
    "point_budget_exhausted",
    "report_stopped_job",
    "rescore_pipeline",
    "same_words",
    "sanitize_screen",
    "scan_pipeline",
    "scrub_keys",
    "search_terms_call",
    "ucb_score",
    "verify_literature",
    "verify_pipeline",
    "verify_queries",
    "watch_candidates",
    "word_pieces",
    "work_summary",
    "works_text",
]

log = logging.getLogger(__name__)

T = TypeVar("T")

KNOWN_PERSPECTIVES: tuple[str, ...] = ("gap", "transfer", "data")
#: ``explorer.*`` prompts that are not exploration perspectives (a card completion, the import's
#: extraction, a post-review revision): never run as a perspective, even when ``[explore] explorers``
#: names them.
NON_PERSPECTIVE_EXPLORERS: frozenset[str] = frozenset({"complete_card", "extract_points", "revise_card"})
#: Stable ``job.progress`` phases (``progress.phase``; message ``explore.phase.<phase>``).
PROGRESS_PHASES: tuple[str, ...] = (
    "starting",
    "clarifying",
    "scanning",
    "waiting",
    "context",
    "exploring",
    "deduplicating",
    "screening",
    "scoring",
    "selecting",
    "verifying",
    "assessing",
    "rescoring",
    "watching",
    "round_completed",
    "reporting",
    "blocked",
    "paused",
    "done",
    "importing",
    "drafting_cards",
)
#: Stable ``agents[].activity_key`` values (message ``explore.activity.<key>`` with ``agents[].args``).
ACTIVITY_KEYS: tuple[str, ...] = (
    "starting",
    "clarifying",
    "scanning",
    "waiting",
    "exploring",
    "screening",
    "scoring",
    "verifying_queue",
    "reasoning",
    "revising_point",
    "assessing",
    "reporting",
    "rescoring",
    "watching",
    "importing",
    "drafting_cards",
    "assessing_points",
)
#: rapidfuzz ``token_set_ratio`` on title + hypothesis at or above this ⇒ duplicate (EXPLORE-PIPELINE §2.4).
DEDUPE_THRESHOLD = 85.0
#: :func:`same_words` of title + hypothesis at or above this ⇒ the same idea, lightly reworded. Only for
#: ideas the user archived (EXPLORE-PIPELINE §2.4): there a card dropped by mistake costs little.
SAME_WORDS_THRESHOLD = 45.0
MAX_ROUNDS_CAP = 50
LLM_ATTEMPTS = 2
LONG_CALLS = frozenset({"judge.reasoning_review", "judge.defect_check"})
MAX_CALL_S = 600.0
"""Time for a call whose answer is a long argument, and the most any call gets. In the retest of
2026-12-30 several answers took just over five minutes: cut off at the usual limit they are lost, and may
be charged all the same. Beyond ten minutes the providers' HTTP clients give up and send the request again."""
SCAN_WORKS = 20
CARD_WORKS = 10
VERIFY_WORKS = 15
#: Works each source returns per query of a card / verification literature lookup (a request costs the
#: same for 5 or 20 results; OpenAlex, metered, returns 30 for its few keyword searches). The local
#: re-ranking reads the whole pool, so a deeper list adds candidates, not noise at the top
#: (2026-11-28: 10 → 20; docs/dev/NOVELTY-RETRIEVAL.md).
CARD_PER_QUERY = 20
#: Keyword queries :func:`verify_queries` adds from the card itself (``build_queries``).
VERIFY_QUERIES = 6
#: Searches per literature lookup (verification, explore card, domain scan) sent to credit-metered
#: services (OpenAlex keyless: 1000 credits = 100 searches a day); the other services receive every query.
METERED_SEARCHES = 2
#: Queued points verified per round on top of ``top_k`` (user-added / selected points).
VERIFY_EXTRA_PER_ROUND = 3
MAX_VERIFY_FAILURES = 3
#: How often the scope question is asked when the answers name no sub-direction.
MAX_SCOPE_ASKS = 3
KNOWN_POINTS_IN_CONTEXT = 40
#: Ideas the user archived for good that an explorer prompt lists (the newest), on top of the others.
BLOCKED_IDEAS_IN_CONTEXT = 100
FINDINGS_IN_CONTEXT = 20
_DIMS = ("N", "S", "F", "V", "C")


class _Blocked(Exception):
    """Internal: the pipeline cannot continue until the user acts (result already prepared)."""

    def __init__(self, reason: str, question_ids: Sequence[str] = ()) -> None:
        super().__init__(reason)
        self.reason = reason
        self.question_ids = list(question_ids)


#: Blocks that no answer can lift: the job fails with this error code.
_FATAL_BLOCKS: dict[str, str] = {
    "direction_missing": "direction.empty",
    "no_subdirections": "direction.no_subdirections",
    "direction_unclear": "direction.unclear",
}


class _StepFailed(OrangeError):
    """Internal: a required LLM step failed after its retries."""

    code = "explore.step_failed"


# ============================================================================================
# pure helpers (public ones are tested directly)
# ============================================================================================


def _dedupe_text(title: str, hypothesis: str) -> str:
    return f"{title} {hypothesis}".casefold()


def word_pieces(text: str) -> Counter[str]:
    """The words of ``text``; of Chinese text, which has no spaces, the pairs of neighbouring characters."""
    out: Counter[str] = Counter()
    normal = unicodedata.normalize("NFKC", text).casefold()
    for run in re.findall(r"[\u3400-\u9fff]+|[^\W_\u3400-\u9fff]+", normal):
        if "\u3400" <= run[0] <= "\u9fff" and len(run) > 1:
            out.update(run[i : i + 2] for i in range(len(run) - 1))
        else:
            out[run] += 1
    return out


def same_words(a: Counter[str], b: Counter[str]) -> float:
    """0-100: how much of two texts' :func:`word_pieces` is common (Dice)."""
    total = a.total() + b.total()
    return 200 * (a & b).total() / total if total else 0.0


def dedupe_cards(
    cards: Sequence[dict[str, Any]],
    existing: Sequence[dict[str, Any]],
    *,
    threshold: float = DEDUPE_THRESHOLD,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Drop cards whose ``title + hypothesis`` is a near duplicate (rapidfuzz ``token_set_ratio`` ≥
    ``threshold``) of an existing point / negative-memory item (``{id, title, hypothesis}``) or of an
    earlier card of the same round. An item the user archived (``by_user``) also catches a card that says
    the same in slightly other words, in Chinese too (:func:`same_words` ≥ ``SAME_WORDS_THRESHOLD``).
    Returns ``(kept, dropped)``; dropped entries are ``{"card", "duplicate_of", "similarity"}`` where
    ``duplicate_of`` is a point id or ``round:<n>``."""
    pool: list[tuple[str, str, Counter[str] | None]] = []
    for e in existing:
        text = _dedupe_text(str(e.get("title", "")), str(e.get("hypothesis", "")))
        pool.append((str(e.get("id")), text, word_pieces(text) if e.get("by_user") else None))
    kept: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    for index, entry in enumerate(cards):
        card = entry["card"]
        text = _dedupe_text(card.get("title", ""), card.get("hypothesis", ""))
        pieces = word_pieces(text)
        best: tuple[float, str] | None = None
        for ref, other, blocked in pool:
            score = fuzz.token_set_ratio(text, other)
            duplicate = score >= threshold
            if not duplicate and blocked is not None:
                score = same_words(pieces, blocked)
                duplicate = score >= SAME_WORDS_THRESHOLD
            if duplicate and (best is None or score > best[0]):
                best = (score, ref)
        if best is not None:
            dropped.append({**entry, "duplicate_of": best[1], "similarity": round(best[0], 1)})
            continue
        kept.append(entry)
        pool.append((f"round:{index}", text, None))
    return kept, dropped


def sanitize_screen(
    output: dict[str, Any], allowed: set[str], marker: str = "[unverified reference removed]"
) -> tuple[dict[str, Any], list[str]]:
    """Keep only work keys from the retrieved set (anti-hallucination, EXPLORE-PIPELINE §2.5).
    ``refuted_by`` citing an unknown key is ignored; if the model's 0 rested on it, the score becomes
    2 (no verifiable evidence either way); unknown keys in the rationale are replaced by ``marker``.
    Returns ``(clean, discarded_keys)``."""
    discarded: list[str] = []
    closest: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in output.get("closest") or []:
        raw = str(item.get("key") or "").strip()
        key = match_key(raw, allowed)
        if key is None:
            if raw:
                discarded.append(raw)
        elif key not in seen:
            seen.add(key)
            closest.append({"key": key, "differences": dict(item.get("differences") or {})})
    n_score = int(output.get("n_score", 0))
    refuted = output.get("refuted_by")
    refuted = str(refuted).strip() if refuted else None
    if refuted:
        known = match_key(refuted, allowed)
        if known is None:
            discarded.append(refuted)
            if n_score == 0:
                n_score = 2
        refuted = known
    if refuted:
        n_score = 0
    rationale, scrubbed = scrub_keys(str(output.get("rationale") or ""), allowed, marker)
    discarded += scrubbed
    return (
        {"n_score": n_score, "refuted_by": refuted, "closest": closest, "rationale": rationale},
        list(dict.fromkeys(discarded)),
    )


def ucb_score(composite: float | None, round_no: int, rounds_considered: int, c: float) -> float:
    """``composite/100 + c * sqrt(ln(R+1) / (1 + rounds_considered))`` (EXPLORE-PIPELINE §2.8)."""
    base = (composite or 0.0) / 100.0
    return base + c * math.sqrt(math.log(round_no + 1) / (1 + max(0, rounds_considered)))


def _clean_evidence(items: Iterable[str], allowed: set[str]) -> list[str]:
    out: list[str] = []
    for item in items:
        if any(key not in allowed for _start, _end, key in quoted_keys(item, allowed)):
            continue  # cites a work that was not retrieved
        if item not in out:
            out.append(item)
    return out


def scrub_keys(
    text: str, allowed: set[str], marker: str = "[unverified reference removed]"
) -> tuple[str, list[str]]:
    """Replace work keys in free text (rationales, arguments) that are not in the retrieved set by
    ``marker`` (anti-hallucination: an invented citation must not survive in stored text). Returns
    ``(text, removed_keys)``."""
    removed: list[str] = []
    out: list[str] = []
    pos = 0
    text = text or ""
    for start, end, key in quoted_keys(text, allowed):
        if key in allowed:
            continue
        removed.append(key)
        out += [text[pos:start], marker]
        pos = end
    return "".join([*out, text[pos:]]), list(dict.fromkeys(removed))


def _mean(values: Sequence[float]) -> float:
    return round(sum(values) / len(values), 6) if values else 0.0


def _build_scores(
    judgements: Sequence[dict[str, Any]],
    *,
    n_cap: int | None,
    allowed: set[str],
    marker: str = "[unverified reference removed]",
    scrubbed: list[str] | None = None,
) -> dict[str, Any] | None:
    """Aggregate judge outputs into the ``scores`` argument of PointService (``None`` when fewer than
    3 judges from 2 families answered). Unknown work keys in rationales are replaced by ``marker``
    (and appended to ``scrubbed``)."""
    valid = [j for j in judgements if j.get("output")]
    families = {j["family"] for j in valid if j.get("family")}
    if len(valid) < 3 or len(families) < 2:
        return None
    rationales: dict[int, str] = {}
    for index, j in enumerate(valid):
        text, removed = scrub_keys(str(j["output"].get("rationale") or ""), allowed, marker)
        rationales[index] = text[:600]
        if scrubbed is not None:
            scrubbed.extend(k for k in removed if k not in scrubbed)
    scores: dict[str, Any] = {}
    for dim in _DIMS:
        judges = []
        evidence: list[str] = []
        for index, j in enumerate(valid):
            raw = j["output"][dim]
            value = float(raw["value"])
            if dim == "N" and n_cap is not None:
                value = min(value, float(n_cap))
            judges.append(
                {
                    "model": j["model"],
                    "family": j.get("family") or "",
                    "value": value,
                    "rationale": rationales[index],
                    "prompt_ref": j["prompt_ref"],
                }
            )
            evidence.extend(raw.get("evidence") or [])
        clean = _clean_evidence(evidence, allowed)[:6] or [f"{dim}: judged on the idea card"]
        scores[dim] = {"value": _mean([j["value"] for j in judges]), "evidence": clean, "judges": judges}
    return scores


def _capped_n(existing: dict[str, Any], cap: int) -> dict[str, Any] | None:
    """Existing N score with every judge capped at ``cap`` (``None`` when nothing changes)."""
    judges = existing.get("judges") or []
    if not judges or all(float(j["value"]) <= cap for j in judges):
        return None
    capped = [{**j, "value": min(float(j["value"]), float(cap))} for j in judges]
    evidence = [*existing.get("evidence", []), f"N capped at {cap} by the verification novelty re-check"]
    return {"value": _mean([j["value"] for j in capped]), "evidence": evidence, "judges": capped}


def work_summary(work: Any) -> dict[str, Any]:
    """The JSON-safe summary of a literature :class:`~orange_core.literature.Work` that pipeline steps
    return and prompts show (at most 400 characters of abstract)."""
    return {
        "key": work.key,
        "title": work.title,
        "year": work.year,
        "venue": work.venue,
        "cited_by": work.cited_by,
        "url": work.url,
        "abstract": (work.abstract or "")[:400],
    }


def works_text(works: Sequence[dict[str, Any]]) -> str:
    """The ``works`` prompt input: one line per :func:`work_summary` (key, title, year, venue,
    citations; indented abstract)."""
    if not works:
        return "No works were retrieved."
    lines = []
    for w in works:
        meta = ", ".join(str(x) for x in (w.get("year"), w.get("venue")) if x)
        if isinstance(w.get("cited_by"), int):
            meta = f"{meta}; cited by {w['cited_by']}" if meta else f"cited by {w['cited_by']}"
        line = f"[{w['key']}] {w.get('title', '')}" + (f" ({meta})" if meta else "")
        if w.get("abstract"):
            line += f"\n    {w['abstract']}"
        lines.append(line)
    return "\n".join(lines)


def card_text(card: dict[str, Any]) -> str:
    """The ``card`` prompt input: the labelled fields of a point card that are set."""
    parts = [
        ("Title", card.get("title")),
        ("Problem", card.get("problem")),
        ("Hypothesis", card.get("hypothesis")),
        ("Motivation", card.get("motivation")),
        ("Method", card.get("method")),
        ("Datasets", ", ".join(card.get("datasets") or [])),
        ("Claimed delta", card.get("claimed_delta")),
        ("Validation idea", card.get("validation_idea")),
        ("Risks", "; ".join(card.get("risks") or [])),
    ]
    return "\n".join(f"{label}: {value}" for label, value in parts if value)


def n_anchors() -> str:
    """The ``n_anchors`` prompt input: the novelty (N) scoring anchors, one per line."""
    return "\n".join(f"- {i}: {text}" for i, text in enumerate(ANCHORS[Dimension.N]))


def _query_in_language(query: str, language: str | None) -> bool:
    """Whether an existing query is written in the retrieval language: English queries carry no CJK
    characters; Chinese queries carry some. ``None`` (older runs): every query counts."""
    if language is None:
        return True
    if normalize_locale(language) == "en":
        return not contains_cjk(query)
    return contains_cjk(query)


def verify_queries(card: dict[str, Any], language: str | None = None) -> list[str]:
    """Literature queries of a point's quick verification (step ``<tag>:lit``): the explorer's own
    search queries (``card["queries"]``, at most 4), the short diverse keyword queries of
    :func:`~orange_core.literature.build_queries` over title, problem, method and claimed delta (at
    most :data:`VERIFY_QUERIES`), and the titles of up to 3 known closest works (``card["closest"]``).
    ``language``: the recorded retrieval language — with ``"en"`` the card's own CJK queries are left
    out (they find nothing in the international databases). The evals (novelty-prior / novelty-fresh)
    call this too, so they measure exactly this retrieval."""
    own_all = [str(q) for q in list(card.get("queries") or [])]
    if language is not None and normalize_locale(language) == "en":
        # filter before slicing: a point whose first queries are all Chinese must still keep the
        # expanded English ones (slicing first would drop them and fall back to CJK terms)
        own = [q for q in own_all if not contains_cjk(q)][:4]
    else:
        own = own_all[:4]
    queries = own
    source = _search_card(card)
    queries += build_queries(
        title=source.get("title"),
        problem=source.get("problem"),
        method=source.get("method"),
        claimed_delta=source.get("claimed_delta"),
        max_queries=VERIFY_QUERIES,
        language=language,
    ).queries
    queries += [str(w["title"]) for w in list(card.get("closest") or [])[:3] if w.get("title")]
    # a query whose words are all in an earlier one (an explorer query and its broadened retry) only
    # repeats it: the earlier query's own broadening covers it
    out: list[str] = []
    seen: list[frozenset[str]] = []
    for q in queries:
        words = query_signature(q)
        if not words or any(words <= earlier for earlier in seen):
            continue
        out.append(q)
        seen.append(words)
    return out


#: Card fields the local re-ranking reads (on this machine only: the full text never leaves it).
IDEA_FIELDS = ("title", "problem", "hypothesis", "method", "claimed_delta")


def _search_card(card: dict[str, Any]) -> dict[str, Any]:
    """``card`` as the literature search and the local ranking read it. The works are in English: of a card
    written in Chinese, Japanese or Korean only the stray Latin words could match them ("filtration", "EF",
    a data set's name), which filled the pool with works of other fields. Such a card is represented by its own
    English search queries, one per text field, so that a term several queries share weighs most."""
    text = " ".join(str(card.get(name) or "") for name in IDEA_FIELDS)
    own = [
        q for q in map(str, card.get("queries") or card.get("search_queries") or []) if q.strip() and not contains_cjk(q)
    ]
    if not own or not mainly_cjk(text):
        return card
    by_field = dict(zip(("title", "method", "claimed_delta", "problem"), own, strict=False))
    return {**card, **{name: by_field.get(name, "") for name in IDEA_FIELDS}}


def idea_fields(card: dict[str, Any]) -> dict[str, str]:
    """The card text the local re-ranking compares retrieved works with (:data:`IDEA_FIELDS`)."""
    return {name: str(card.get(name) or "") for name in IDEA_FIELDS if card.get(name)}


def idea_vocabulary(card: dict[str, Any]) -> frozenset[str]:
    """Every term the local re-ranking of ``card`` can match in a work: what a stored abstract profile
    must keep for that ordering to be exact (:mod:`orange_core.literature.terms`; the evals build their
    fixtures' profiles from it)."""
    return query_vocabulary(idea_fields(_search_card(card)))


async def novelty_lookup(
    literature: Any,
    card: dict[str, Any],
    queries: list[str],
    *,
    limit: int,
    per_query: int = CARD_PER_QUERY,
    seed_filter: Callable[[Work], Awaitable[bool]] | None = None,
) -> NoveltyCandidates:
    """The novelty literature lookup of one card (an explore card's screen, a point's quick
    verification): one any-term query of the card's strongest terms (only words ``queries`` send
    anyway, :func:`~orange_core.literature.queries.any_query`), then ``queries``, then the citation-graph
    neighbours of the first hits (OpenAlex ids only), all fused; the pool is re-ranked on this machine
    against the card (:func:`idea_fields`). OpenAlex receives the first :data:`METERED_SEARCHES`
    searches, the any-term query first. Only with ``[literature] external_search = "full"`` (never the
    default) OpenAlex also gets one semantic search of the card's title, problem and method (10 more
    credits). ``seed_filter``: which works may seed the citation stage (default: the first hits; the
    novelty-fresh eval admits only works published before its cutoff)."""
    source = _search_card(card)
    wide = any_query(
        queries,
        title=source.get("title"),
        keywords=[str(q) for q in list(card.get("queries") or [])],
        problem=source.get("problem"),
        method=source.get("method"),
        claimed_delta=source.get("claimed_delta"),
    )
    return await cheap_novelty_candidates(
        literature,
        queries,
        per_query=per_query,
        limit=limit,
        metered_searches=METERED_SEARCHES,
        any_queries=[wide] if wide else [],
        idea=idea_fields(source),
        citations=True,
        seed_filter=seed_filter,
        semantic_text=_semantic_text(literature, source),
    )


def _semantic_text(literature: Any, card: dict[str, Any]) -> str | None:
    """The card text of the semantic search — only in ``external_search = "full"`` mode."""
    settings = getattr(literature, "settings", None)
    if getattr(settings, "external_search", None) != "full":
        return None
    text = "\n".join(str(card.get(f) or "") for f in ("title", "problem", "method") if card.get(f))
    return text[:2000] or None


#: Keyword queries a literature-scout expansion adds at most, and terms per query.
EXPANSION_QUERIES = 4
EXPANSION_TERMS = 5


def search_terms_call(
    s: ExploreServices,
    card: dict[str, Any],
    *,
    stage: str = "verify",
    language: str | None = None,
    **attribution: Any,
) -> AgentCall[Any]:
    """The ``literature_scout.search_terms`` call for a card, as the verify pipeline's step
    ``<tag>:terms`` makes it (the evals use this to measure the expansion). Its output is only
    keyword queries, so the call's output language is the retrieval language (default: the derived
    one; durable pipelines pass the value recorded in their settings step)."""
    return s.make_call(
        "literature_scout",
        "literature_scout.search_terms",
        {"card": card_text(card)},
        SearchTerms,
        attribution=s.attribution("literature_scout", stage=stage, **attribution),
        language=s.retrieval_language if language is None else language,
    )


def expansion_queries(output: dict[str, Any] | None, language: str | None = None) -> list[str]:
    """The keyword queries of a ``SearchTerms`` output, each reduced to at most
    :data:`EXPANSION_TERMS` keywords (:func:`~orange_core.literature.keywords.extract_keywords`: stop
    words, filler and punctuation dropped), duplicates and empty ones removed, at most
    :data:`EXPANSION_QUERIES`. Only these keywords leave the machine (and in ``keywords_only`` mode the
    literature service reduces them once more). ``language="en"`` (the retrieval language) leaves CJK
    terms out; when nothing remains, all terms are used instead (logged) — never search with nothing."""
    out: list[str] = []
    for raw in list((output or {}).get("queries") or [])[: EXPANSION_QUERIES * 2]:
        words = extract_keywords(normalize_query(str(raw), max_chars=200), max_terms=EXPANSION_TERMS)
        if language is not None and normalize_locale(language) == "en":
            words = [w for w in words if not contains_cjk(w)]
        query = " ".join(words)
        if query and query not in out:
            out.append(query)
    if not out and language is not None and normalize_locale(language) == "en":
        log.info("no English terms in the scout output; using all terms instead")
        return expansion_queries(output)
    return out[:EXPANSION_QUERIES]


async def verify_literature(
    literature: Any,
    card: dict[str, Any],
    *,
    limit: int = VERIFY_WORKS,
    per_query: int = CARD_PER_QUERY,
    seed_filter: Callable[[Work], Awaitable[bool]] | None = None,
    language: str | None = None,
) -> NoveltyCandidates:
    """The literature lookup of a point's quick verification (step ``<tag>:lit``):
    :func:`novelty_lookup` with :func:`verify_queries`. The evals (novelty-prior / novelty-fresh) call
    this too, so they measure exactly this retrieval (``seed_filter``: see :func:`novelty_lookup`; the
    pipeline never sets it; ``language``: the retrieval language)."""
    return await novelty_lookup(
        literature,
        card,
        verify_queries(card, language=language),
        limit=limit,
        per_query=per_query,
        seed_filter=seed_filter,
    )


# Former module-private names (kept for older callers; the public names are the contract).
_work_summary = work_summary
_works_text = works_text
_card_text = card_text
_n_anchors = n_anchors


def _lookup_card(card: dict[str, Any]) -> dict[str, Any]:
    """The JSON-serialisable card part a novelty lookup step reads (its text and its own queries:
    an explorer card's ``search_queries``, a point's ``queries``)."""
    out: dict[str, Any] = {name: str(card.get(name) or "") for name in IDEA_FIELDS}
    own = [str(q) for q in card.get("queries") or card.get("search_queries") or []]
    # the English ones first (what ``_search_card`` ranks by): they may follow four or more CJK ones
    out["queries"] = ([q for q in own if not contains_cjk(q)] or own)[:4]
    return out


def _work_ref(work: dict[str, Any], differences: dict[str, str] | None = None) -> dict[str, Any]:
    return WorkRef(
        key=work["key"],
        title=work.get("title") or work["key"],
        year=work.get("year"),
        venue=work.get("venue"),
        url=work.get("url"),
        verified=True,  # comes from a real literature lookup in this run
        differences={k: v for k, v in (differences or {}).items() if v},
    ).model_dump(mode="json")


async def _gather(aws: Sequence[Awaitable[T]]) -> list[T]:
    """Await steps started in a fixed order; re-raise the first failure (in list order) after all ended."""
    results = await asyncio.gather(*aws, return_exceptions=True)
    for r in results:
        if isinstance(r, BaseException):
            raise r
    return list(results)  # type: ignore[arg-type]


# ============================================================================================
# step functions (run inside ctx.step; module-level so they are easy to reason about)
# ============================================================================================


@dataclass(frozen=True)
class LlmSpec:
    """Everything an LLM step needs; the call is built *inside* the step (prompt files and routing
    are read there)."""

    role: str
    prompt_id: str
    vars: dict[str, Any]
    output_type: type[BaseModel]
    stage: str
    idem: str
    job_id: str | None = None
    point_id: str | None = None
    card: str | None = None
    """Card of the round (``r1:3``) for calls made before the card is a point (cost reports)."""
    allow_needs_input: bool = False
    model_override: str | None = None
    language: str | None = None
    """Output language (default: the workspace's ``agent_language``; paper text: ``paper_language``)."""
    retrieval_language: str | None = None
    """The recorded retrieval language (settings step): query fields of the output are written in it
    when it differs from the output language. ``None``: no retrieval instruction (older runs)."""
    avoid_families: tuple[str, ...] | None = None
    """A family rule for this call (the review stage's reviewers): ``None`` — none; else the families
    the call must not be served by. Fallbacks of such a family, or of a family Orange does not know, are
    dropped from the call, and a result served by one is an error (``models.same_family``) — the
    runtime may fall back, and the model that answered is what counts."""


def _result_payload(s: ExploreServices, result: AgentResult[Any]) -> dict[str, Any]:
    return {
        "output": result.output.model_dump(mode="json") if result.output is not None else None,
        "needs_input": result.needs_input.model_dump(mode="json") if result.needs_input is not None else None,
        "model": result.model.ref,
        "family": s.family_of(result.model) or "",
        "prompt_ref": result.prompt_ref,
        "trace_id": result.trace_id,
        "cost_usd": result.usage.cost_usd,
    }


async def _llm_step(s: ExploreServices, spec: LlmSpec) -> dict[str, Any]:
    """Run one structured call through the metered runtime. Runtime failures are retried once and
    then returned as ``{"error": {...}}`` (the pipeline decides); budget and routing errors raise.

    A call that timed out is not repeated unchanged (it would most likely time out, and be charged,
    again): the retry has twice the time and starts with the role's next fallback model, if any."""
    attribution = s.attribution(
        spec.role, stage=spec.stage, job_id=spec.job_id, point_id=spec.point_id, card=spec.card
    )
    last: RuntimeFailure | None = None
    for attempt in range(LLM_ATTEMPTS):
        call: AgentCall[Any] = s.make_call(
            spec.role,
            spec.prompt_id,
            spec.vars,
            spec.output_type,
            attribution=attribution,
            allow_needs_input=spec.allow_needs_input,
            model_override=spec.model_override,
            metadata={"idem": spec.idem if attempt == 0 else f"{spec.idem}#retry{attempt}"},
            language=spec.language,
            retrieval_language=spec.retrieval_language,
        )
        if spec.prompt_id in LONG_CALLS:
            call = call.model_copy(update={"timeout_s": max(call.timeout_s, MAX_CALL_S)})
        if spec.avoid_families is not None:
            call = _within_family_rule(s, call, spec.avoid_families)
        if isinstance(last, AgentTimeout):
            call = _after_timeout(call)
        try:
            result = await s.runtime.run(call)
        except ModelUnavailable as exc:
            last = exc
            break
        except RuntimeFailure as exc:
            last = exc
            log.warning("%s (%s) failed: %s", spec.prompt_id, spec.role, exc.code)
            continue
        if result.output is None and result.needs_input is None:
            last = RuntimeFailure("empty agent result")
            continue
        if spec.avoid_families is not None:
            served = s.family_of(result.model)
            if served is None or served in spec.avoid_families:
                return {
                    "error": {"code": "models.same_family",
                              "message": f"{result.model.ref} ({served or 'unknown family'}) may not answer for {spec.role}"},
                    "model": result.model.ref, "family": served or "", "prompt_ref": result.prompt_ref,
                }  # fmt: skip
        return _result_payload(s, result)
    assert last is not None
    return {"error": {"code": last.code, "message": last.message}, "model": None, "family": ""}


def _after_timeout(call: AgentCall[Any]) -> AgentCall[Any]:
    """The retry of a call that timed out: twice the time (at most ``MAX_CALL_S``), the next fallback
    model first."""
    update: dict[str, Any] = {"timeout_s": max(call.timeout_s, min(call.timeout_s * 2, MAX_CALL_S))}
    if call.fallback_models:
        update |= {"model": call.fallback_models[0], "fallback_models": call.fallback_models[1:]}
    return call.model_copy(update=update)


def _within_family_rule(s: ExploreServices, call: AgentCall[Any], avoid: tuple[str, ...]) -> AgentCall[Any]:
    """``call`` without the fallbacks a family rule forbids (an avoided or unknown family)."""
    kept = []
    for ref in call.fallback_models:
        family = s.family_of(ref)
        if family is not None and family not in avoid:
            kept.append(ref)
    return call if len(kept) == len(call.fallback_models) else call.model_copy(update={"fallback_models": kept})


def _start_job(s: ExploreServices, job_id: str) -> dict[str, Any]:
    if not s.jobs.exists(job_id):
        return {"has_job": False, "attempt": 0, "rounds_completed": 0, "progress": {}, "terminal": None}
    job = s.jobs.get(job_id)
    attempt = job.resumes
    if job.state in (JobState.COMPLETED, JobState.FAILED, JobState.CANCELLED):
        return {
            "has_job": True,
            "attempt": attempt,
            "terminal": job.state.value,
            "rounds_completed": 0,
            "progress": {},
        }
    s.jobs.set_state(
        job_id, JobState.RUNNING, actor=Actor.system("explore"), idem=f"{job_id}:a{attempt}:start"
    )
    return {
        "has_job": True,
        "attempt": attempt,
        "rounds_completed": job.rounds_completed,
        "progress": dict(job.progress),
        "terminal": None,
    }


def _set_job_state(
    s: ExploreServices, job_id: str, state: str, reason: str | None, error: str | None, idem: str
) -> str:
    if not s.jobs.exists(job_id):
        return state
    current = s.jobs.get(job_id).state
    if current.value == state:
        return state
    if not allowed_transition(current, state):
        return current.value
    s.jobs.set_state(job_id, state, reason=reason, error=error, actor=Actor.system("explore"), idem=idem)
    return state


def _write_progress(s: ExploreServices, job_id: str, progress: dict[str, Any], idem: str) -> None:
    if not s.jobs.exists(job_id):
        return
    status = s.budget.status("job", job_id)
    data = {
        **progress,
        "spent": round(status.spent, 4),
        "budget": None if status.limit is None else round(status.limit, 4),
        "currency": status.currency,
        "open_questions": len(s.questions.list()),
    }
    s.jobs.progress(job_id, data, state=s.jobs.get(job_id).state, idem=idem)


def _control(s: ExploreServices, job_id: str) -> str:
    return s.jobs.control_of(job_id).value if s.jobs.exists(job_id) else "run"


def _read_direction(s: ExploreServices) -> dict[str, Any]:
    view = s.direction.get()
    return {
        "text": view.text,
        "sha": view.text_sha256,
        "kind": view.kind,
        "analyzed": view.analyzed,
        "scanned": view.scanned,
        "selected": list(view.selected),
        "scope_question_id": view.scope_question_id,
        "clarification_questions": dict(view.clarification_questions),
        "subdirections": [sd.model_dump(mode="json") for sd in view.subdirections],
    }


def _question_state(s: ExploreServices, qid: str) -> dict[str, Any] | None:
    try:
        q = s.questions.get(qid)
    except OrangeError:
        return None
    return {
        "status": q.status.value,
        "answer": q.answer,
        "option_index": q.option_index,
        "blocking": q.blocking,
        "job_ids": list(q.job_ids),
    }


def _join_question(s: ExploreServices, qid: str, job_id: str, idem: str) -> dict[str, Any]:
    """Add ``job_id`` to the waiters of the open question ``qid`` (asked by a scan job, an earlier
    exploration or a job-less analysis), so ``question.answered`` names this job and the server
    delivers the answer to its workflow at once. Uses the open-duplicate path of
    ``QuestionService.ask`` (``question.reasked``)."""
    q = s.questions.get(qid)
    if not q.is_open or job_id in q.job_ids:
        return {"joined": job_id in q.job_ids}
    if q.blocking != s.questions.is_blocking(q.category):
        # the ask policy changed since the question was asked: asking again would create a second
        # question instead of joining this one
        log.warning("cannot register job %s as a waiter of %s (ask policy changed)", job_id, qid)
        return {"joined": False}
    joined = s.questions.ask(
        q.text,
        q.why,
        options=q.options,
        category=q.category,
        point_id=q.point_id,
        job_id=job_id,
        stage=q.stage,
        asked_by=q.asked_by,
        idem=idem,
    )
    if joined.id != qid:  # pragma: no cover - an older open duplicate with the same text exists
        log.warning("job %s joined %s instead of %s", job_id, joined.id, qid)
    return {"joined": joined.id == qid}


#: ``job.progress`` phases inside a round (used to recognise an interrupted round on resume).
_ROUND_WORK_PHASES: frozenset[str] = frozenset(
    {"context", "exploring", "deduplicating", "screening", "scoring", "selecting", "verifying", "assessing"}
)
#: Round phases only reached after all candidates were created and selection completed.
_ROUND_VERIFYING_PHASES: frozenset[str] = frozenset({"verifying", "assessing"})


def _idem_attempt(idem: str | None, job_id: str) -> int | None:
    """For an idempotency key ``<job_id>:a<attempt>:...``, return ``attempt`` (else ``None``)."""
    if not idem or not idem.startswith(f"{job_id}:a"):
        return None
    attempt_part, sep, _ = idem[len(job_id) + 2 :].partition(":")
    return int(attempt_part) if sep and attempt_part.isdigit() else None


def _round_idem_tail(
    idem: str | None, job_id: str, rnd: int, *, before_attempt: int | None = None
) -> str | None:
    """For an idempotency key ``<job_id>:a<attempt>:r<rnd>:<tail>``, return ``<tail>`` (else ``None``)."""
    if not idem or not idem.startswith(f"{job_id}:a"):
        return None
    rest = idem[len(job_id) + 2 :]
    attempt_part, sep, after_attempt = rest.partition(":")
    if not sep or not attempt_part.isdigit():
        return None
    if before_attempt is not None and int(attempt_part) >= before_attempt:
        return None
    round_prefix = f"r{rnd}:"
    if not after_attempt.startswith(round_prefix):
        return None
    return after_attempt[len(round_prefix) :]


def _round_resume_state(s: ExploreServices, job_id: str, rnd: int, attempt: int) -> dict[str, Any]:
    """Derive how far an earlier attempt of ``job_id`` got in round ``rnd``, from recorded events of
    this job (called inside ``explore:settings``, so crash replays of the resumed attempt stay
    deterministic):

    * ``resume_phase``: ``"verifying"`` once selection completed or verification started (``job.progress``
      phase ``verifying`` / ``assessing``, or round selection ageing / round findings / verification
      events); ``"selecting"`` once all candidates of round ``rnd`` were created (``job.progress`` phase
      ``selecting`` or selection enqueue events); ``None`` otherwise (round ``rnd`` runs from the start).
    * ``prior_round_live``: live candidates already created in round ``rnd`` by earlier attempts
      (``point.created`` with ``:r<rnd>:create:<i>`` not immediately pre-gate archived with ``:archive``;
      for round 1 of an old log lacking those keys, falls back to ``progress.points_added`` once
      selection/verification was reached).
    * ``watch_done``: ``True`` once round ``rnd`` already started in an earlier attempt, so the round-1
      literature watch does not run again on resume."""
    if attempt <= 0 or not s.jobs.exists(job_id):
        return {"resume_phase": None, "prior_round_live": 0, "watch_done": False}
    record = s.workspace.state.jobs.get(job_id)
    since = max(0, (record.created_seq if record else 1) - 1)
    reached_verifying = False
    reached_selecting = False
    round_started = False
    created_idems: set[str] = set()
    archived_create_idems: set[str] = set()
    progress_added_r1 = 0

    for event in s.workspace.events.effective_events(since):
        ev_attempt = _idem_attempt(event.idem, job_id)
        if ev_attempt is not None and ev_attempt >= attempt:
            continue
        if event.type == xev.JOB_PROGRESS and event.subject == job_id:
            raw = event.data.get("progress")
            prog = raw if isinstance(raw, dict) else {}
            ev_round = prog.get("round")
            ev_phase = prog.get("phase")
            if isinstance(ev_round, int) and not isinstance(ev_round, bool) and ev_round == rnd:
                if ev_phase in _ROUND_VERIFYING_PHASES:
                    reached_verifying = True
                    round_started = True
                elif ev_phase == "selecting":
                    reached_selecting = True
                    round_started = True
                elif ev_phase in _ROUND_WORK_PHASES:
                    round_started = True
                if rnd == 1:
                    added = prog.get("points_added")
                    if isinstance(added, int) and not isinstance(added, bool) and added > progress_added_r1:
                        progress_added_r1 = added
        tail = _round_idem_tail(event.idem, job_id, rnd, before_attempt=attempt)
        if tail is None:
            continue
        if event.type == "point.created" and tail.startswith("create:"):
            assert event.idem is not None
            created_idems.add(event.idem)
            round_started = True
        elif event.type == "point.archived" and tail.startswith("create:") and tail.endswith(":archive"):
            assert event.idem is not None
            archived_create_idems.add(event.idem.removesuffix(":archive"))
        elif tail.startswith(("select:age:", "findings:", "v:")):
            reached_verifying = True
            round_started = True
        elif tail.startswith("select:enqueue:"):
            reached_selecting = True
            round_started = True

    resume_phase = "verifying" if reached_verifying else ("selecting" if reached_selecting else None)
    if created_idems:
        prior_round_live = len(created_idems - archived_create_idems)
    elif rnd == 1 and resume_phase is not None:
        prior_round_live = progress_added_r1
    else:
        prior_round_live = 0
    return {
        "resume_phase": resume_phase,
        "prior_round_live": prior_round_live,
        "watch_done": round_started,
    }


def _explore_settings(
    s: ExploreServices, params: ExploreParams, start: dict[str, Any], job_id: str
) -> dict[str, Any]:
    cfg = s.workspace.config
    available = set(s.prompts.ids())
    explorers = [
        p
        for p in dict.fromkeys(cfg.explore.explorers)
        if p not in NON_PERSPECTIVE_EXPLORERS and f"explorer.{p}" in available
    ] or list(KNOWN_PERSPECTIVES)
    # Preflight all parallel perspectives together, before the direction gate spends tokens.
    _preflight_prices(s, *(f"explorer.{p}" for p in explorers), "direction_clarifier")
    progress = start.get("progress") or {}
    if params.budget is not None:
        status = s.budget.status("job", job_id)
        if status.limit_source != "set":
            s.budget.set_limit(
                "job",
                job_id,
                float(params.budget),
                cfg.budget.currency,
                actor=Actor.user(),
                idem=f"{job_id}:budget",
            )
    start_round = int(start.get("rounds_completed") or 0) + 1
    attempt = int(start.get("attempt") or 0)
    resume = (
        _round_resume_state(s, job_id, start_round, attempt)
        if start.get("has_job") and attempt > 0
        else {"resume_phase": None, "prior_round_live": 0, "watch_done": False}
    )
    counts = _job_counts(s, job_id) if start.get("has_job") and attempt > 0 else None
    has_counts = counts is not None and (counts["points_added"] > 0 or counts["points_dropped"] > 0)
    points_added = counts["points_added"] if has_counts else int(progress.get("points_added") or 0)
    points_dropped = counts["points_dropped"] if has_counts else int(progress.get("points_dropped") or 0)
    return {
        **_verification_settings(s, params.depth),
        "hours": float(params.hours or cfg.explore.max_hours),
        "max_rounds": max(1, min(int(params.max_rounds or cfg.explore.max_rounds), MAX_ROUNDS_CAP)),
        "top_k": max(1, int(params.top_k or cfg.explore.top_k)),
        "explorers": explorers,
        # the output schema allows at most MAX_CARDS_PER_EXPLORER cards: asking for more would make
        # every explorer output fail validation
        "cards_per_explorer": max(1, min(int(cfg.explore.cards_per_explorer), MAX_CARDS_PER_EXPLORER)),
        "idle_rounds_stop": int(cfg.explore.idle_rounds_stop),
        "exploration_c": float(cfg.explore.exploration_c),
        "verify_mode": cfg.points.verify_mode,
        "watch_points": int(cfg.explore.literature_watch_points),
        "watch_days": int(cfg.explore.literature_watch_days),
        # the client showed the user's reasons before the start (absent in older recordings: nothing is passed on)
        "my_reasons": params.use_my_reasons is True,
        "start_round": start_round,
        # a cancel request is honoured between the paid stages of a round (absent in older recordings)
        "stage_cancel": True,
        "resume_phase": resume["resume_phase"],
        "prior_round_live": resume["prior_round_live"],
        "watch_done": resume["watch_done"],
        "idle_rounds": int(progress.get("idle_rounds") or 0),
        "points_added": points_added,
        "points_dropped": points_dropped,
        "budget": params.budget,
    }


def _preflight_prices(s: ExploreServices, *roles: str) -> None:
    """Check routed models together, leaving optional roles and other routing errors to their stage."""
    for role in roles:
        try:
            s.require_priced_role(role)
        except PriceUnknown:
            raise
        except OrangeError:
            continue


def _verification_settings(
    s: ExploreServices, depth: Any, *, revise: bool = False, resume_job_id: str | None = None
) -> dict[str, Any]:
    settings = common_settings(s, depth)
    if resume_job_id:
        # A finished point can already be queued again, and an inconclusive one can be retried.
        # Only this job's committed finish transitions count, including a batch's suffixed idems.
        record = s.workspace.state.jobs.get(resume_job_id)
        settings["finished"] = {
            e.subject: e.data["to"]
            for e in s.workspace.events.effective_events(record.created_seq if record else 0)
            if e.type == "point.transitioned"
            and e.data.get("action") == Action.FINISH_VERIFY.value
            and _idem_attempt(e.idem, resume_job_id) is not None
        }
    revise_after = bool(getattr(s.workspace.config.points, "revise_after_review", True))
    # Pin the prompt, output type and steps. Recordings without this key keep the previous rule.
    settings["review_rule"] = review_rule.RULE
    settings["revise_after_review"] = revise_after
    # Between the paid stages of a verification: honour cancel requests instead of paying the rest
    # (absent in runs recorded before this existed, so replays keep their recorded step sequence).
    settings["verify_stage_cancel"] = True
    roles = ["novelty_critic"]
    if settings.get("query_expansion"):
        roles.append("literature_scout")
    if settings.get("targets"):
        roles.append("venue_assessor")
    if revise or (revise_after and settings.get("depth") in ("standard", "deep")):
        roles.append("explorer")
    _preflight_prices(s, *roles)
    return settings


def _routed(s: ExploreServices, role: str) -> bool:
    """``role`` has a model in the routing table (no error)."""
    try:
        return s.route(role).primary is not None
    except OrangeError:
        return False


def common_settings(s: ExploreServices, depth: Any) -> dict[str, Any]:
    """Settings every pipeline reads at its start (step ``*:settings``): depth, locale, currency,
    venue targets, save threshold, the evaluation basis (``[venues] systems``), the MVE ``constraints`` text, and ``query_expansion`` (``[literature]
    query_expansion`` and a routed ``literature_scout``: a quick verification of a point without search
    queries asks that model for some first, step ``<tag>:terms``). Runs recorded before a key existed
    replay their recorded settings, so a new key never changes the step sequence of an older run."""
    cfg = s.workspace.config
    return {
        "query_expansion": bool(getattr(cfg.literature, "query_expansion", True))
        and _routed(s, "literature_scout"),
        # the derived retrieval language (plan §5.13): recorded here so a replay reads the same value;
        # absent from runs recorded before it existed (they keep their original queries and instructions)
        "retrieval_language": s.retrieval_language,
        # a direction written in Chinese gets the scout's English queries also when it contains English words
        "scan_terms_for_cjk": True,
        "depth": str(getattr(depth, "value", depth) or cfg.points.verify_depth),
        "locale": cfg.locale.agent_language,
        "currency": cfg.budget.currency,
        "targets": [{"id": t.id, "priority": t.priority} for t in cfg.venues.targets],
        # a venue the user gave with the point is assessed first and recorded, but takes no part in the save
        # rule (absent in runs recorded before it existed: they keep their recorded step sequence)
        "assess_user_venue": True,
        # ... also when it is one of the configured targets (then it counts for the save rule, as configured)
        "user_venue_first": True,
        "save_threshold": cfg.venues.save_threshold,
        # canonical ids (``cas`` -> ``cas2025``), deduplicated: the judges and ``verdict.record`` see the
        # same system ids as GET …/venues and the locale catalogue
        "systems": _basis_systems(cfg.venues.systems),
        "constraints": (
            f"Minimal verification experiment limits: at most {cfg.mve.wall_clock_hours:g} h wall-clock, "
            f"{cfg.mve.gpu_hours:g} GPU-hours (CPU only if no GPU), {cfg.mve.llm_cost_per_point:g} "
            f"{cfg.budget.currency} of LLM cost per point; public data subsets or synthetic data only. "
            f"Verification budget per point: {cfg.budget.per_point_verify:g} {cfg.budget.currency}."
        ),
    }


_common_settings = common_settings


def _basis_systems(systems: Iterable[str]) -> list[str]:
    from orange_core.venues.systems import canonical_system_id

    return [s for s in dict.fromkeys(canonical_system_id(str(x)) for x in systems) if s]


def _panel(s: ExploreServices) -> list[dict[str, Any]]:
    return [{"model": m.ref, "family": s.family_of(m) or ""} for m in s.judge_panel()]


def _pick_critic(s: ExploreServices, avoid: list[str]) -> str:
    return s.pick_model("novelty_critic", avoid_families=avoid).ref


def _families(s: ExploreServices, refs: Iterable[str | None]) -> list[str]:
    out = []
    for ref in refs:
        if ref:
            fam = s.family_of(ref)
            if fam and fam not in out:
                out.append(fam)
    return out


def _round_context(s: ExploreServices) -> dict[str, Any]:
    view = s.direction.get()
    selected = [sd for sd in view.subdirections if sd.selected]
    known = [
        {"id": p.id, "title": p.title, "hypothesis": p.hypothesis}
        for p in s.points.all()
        if p.status is not PointStatus.ARCHIVED
    ]
    negative = [
        {
            "id": n.id,
            "title": n.title,
            "hypothesis": n.hypothesis,
            "reason": n.reason,
            "by_user": n.by_user,
            "at_seq": n.at_seq,
        }
        for n in s.points.negative_memory(include_rejected=True)
    ]
    # what the explorers were told is for the report: here it would outlive the switch
    findings = [f.text for f in s.workspace.state.memory.findings if f.kind != MY_REASONS][-FINDINGS_IN_CONTEXT:]
    return {
        "direction": view.text,
        "clarifications": s.direction.clarifications_text(),
        "subdirections": [{"id": sd.id, "title": sd.title, "summary": sd.summary} for sd in selected],
        "known": known,
        "negative": negative,
        "findings": findings,
    }


def _known_lines(known: Sequence[Mapping[str, Any]]) -> str:
    """The ``known_points`` block of the explorer prompts."""
    return "\n".join(f"- {p['id']}: {plain_line(p['title'])} | {plain_line(p['hypothesis'])}" for p in known) or "none"


def _negative_lines(negative: Sequence[Mapping[str, Any]]) -> str:
    """The ``negative_memory`` block of the explorer prompts: first the ideas the user archived, newest
    first, so that newer failures never push them out; then the last ``KNOWN_POINTS_IN_CONTEXT`` others.
    A context recorded without ``by_user`` has only others."""
    blocked = sorted((n for n in negative if n.get("by_user")), key=lambda n: n["at_seq"], reverse=True)
    others = [n for n in negative if not n.get("by_user")]

    def why(n: Mapping[str, Any]) -> str:
        return n["reason"] or ("the researcher does not want this idea" if n.get("by_user") else "unknown")

    return (
        "\n".join(
            f"- {plain_line(n['title'])} | {plain_line(n['hypothesis'])} | reason: {plain_line(why(n))}"
            for n in [*blocked[:BLOCKED_IDEAS_IN_CONTEXT], *others[-KNOWN_POINTS_IN_CONTEXT:]]
        )
        or "none"
    )


def _notes_for_round(s: ExploreServices, job_id: str, rnd: int, idem: str) -> dict[str, Any] | None:
    """The user's reasons for the explorers of this round (``None``: the project's switch is off by now, or
    there are none). Which points they speak of is recorded before anything is sent, once per job and again
    when the points change: the report shows it."""
    if not s.workspace.config.explore.use_my_reasons:
        return None
    notes = researcher_notes(s.workspace.state, utcnow())
    if not notes.lines:
        return None
    told = [f for f in s.workspace.state.memory.findings if f.kind == MY_REASONS and f.job_id == job_id]
    if not told or set(str(told[-1].data.get("ids")).split(", ")) != set(notes.ids):
        _record_findings(s, job_id, rnd, [_finding(MY_REASONS, ids=", ".join(notes.ids))], f"{idem}:my_reasons")
    return {"text": notes.text, "ids": notes.ids}


async def _round_context_and_knowledge(
    s: ExploreServices, metering: dict[str, Any] | None = None, notes_for: dict[str, Any] | None = None
) -> dict[str, Any]:
    """:func:`_round_context` plus the knowledge-base passages for the direction (``"knowledge"``) and, with
    ``notes_for`` (the arguments of :func:`_notes_for_round`), the user's reasons (``"notes"``).

    One durable step, not two: the knowledge base used to be absent in every server, so a run recorded
    then has no separate knowledge step, and adding one would shift the step sequence it replays. The same
    holds for the reasons. A context recorded without ``"knowledge"`` or ``"notes"`` reads as ``"none"``."""
    usage = metering or {}
    attribution = s.attribution(
        "embedder", stage=str(usage.get("stage") or "explore"), job_id=usage.get("job_id")
    )
    with request_metering(attribution, idem=usage.get("idem")):
        context = _round_context(s)
        context["notes"] = _notes_for_round(s, **notes_for) if notes_for else None
        context["knowledge"] = await _kb_snippets(s, context["direction"])
        return context


async def _kb_snippets(s: ExploreServices, text: str) -> str:
    if s.kb is None:
        return "none"
    try:
        hits = await s.kb.search(text[:500], k=4)
    except Exception as exc:
        if isinstance(exc, BudgetExceeded) and in_durable_job():
            raise
        log.warning("knowledge-base search failed: %s", exc)
        return "none"
    lines = [f"- {h.title or h.doc_id}: {' '.join(h.text.split())[:300]}" for h in hits]
    return "\n".join(lines) or "none"


def _literature_usage(
    run: _Run, name: str, stage: str, point_id: str | None = None, card: str | None = None
) -> dict[str, Any]:
    """Attribution of a literature lookup step (its counts become one ``budget.literature_used``)."""
    return {"job_id": run.job_id, "point_id": point_id, "stage": stage, "card": card, "idem": run.idem(name)}


async def _record_literature_use(
    s: ExploreServices, calls: LiteratureCalls, usage: dict[str, Any] | None
) -> None:
    """Write the requests counted by a lookup step (one event; nothing when nothing was counted).

    A failure is only logged: counting must never fail the lookup it counts."""
    if usage is None or calls.empty:
        return
    data = LiteratureUseData(
        job_id=usage.get("job_id"),
        point_id=usage.get("point_id"),
        stage=usage.get("stage"),
        card=usage.get("card"),
        **calls.as_json(),
    )
    idem = f"budget.literature_used:{usage['idem']}" if usage.get("idem") else None
    try:
        if s.workspace.in_transaction:
            s.budget.record_literature_use(data, idem=idem)
        else:
            await asyncio.to_thread(s.budget.record_literature_use, data, idem=idem)
    except Exception as exc:
        log.warning("cannot record the literature requests of %s: %s", usage.get("idem"), exc)


#: Reference works of the user put into a verification's candidate pool (on top of ``VERIFY_WORKS``).
MAX_REFERENCE_WORKS = 5
MAX_REFERENCE_LOOKUPS = 15


async def _point_references(
    s: ExploreServices,
    pid: str,
    usage: dict[str, Any],
    draft_only: bool = False,
    pdf_cache: PdfCache | None = None,
) -> dict[str, Any]:
    """Step body (``<tag>:refs``): resolve the point's papers and PDFs that have no resolution yet
    (:mod:`orange_core.explore.references`), record the resolutions — and, while the card has no closest
    work, the resolved works as its closest works — and return the ``papers`` text of the card completion
    (``{"papers": str, "recorded": bool}``; the text may hold PDF excerpts: it stays in the step result,
    the point's events carry only metadata). ``draft_only``: nothing is recorded once the point is no
    longer a draft (the user confirmed it meanwhile). ``pdf_cache``: the job's
    :class:`~orange_core.explore.references.PdfCache` (the draft job: an imported PDF is parsed and
    identified once for all the points created from it)."""
    if not s.points.exists(pid):
        return {"papers": "none", "recorded": False}
    user = s.points.get(pid).user_inputs
    if user is None:
        return {"papers": "none", "recorded": False}
    papers, pdfs = pending_references(user)
    with count_literature_calls() as calls:
        fresh = ResolvedReferences()
        if papers or pdfs:
            fresh = await resolve_references(
                s.literature, s.workspace.root, papers, pdfs, app_config=s.app_config, pdf_cache=pdf_cache
            )
        redone = {(r.kind == "pdf", r.pdf_path if r.kind == "pdf" else r.input) for r in fresh.references}
        earlier = user.model_copy(
            update={
                "references": [
                    r
                    for r in user.references
                    if (r.kind == "pdf", r.pdf_path if r.kind == "pdf" else r.input) not in redone
                ],
                "pdfs": [p for p in user.pdfs if p not in pdfs],
            }
        )
        context = await reference_context(
            s.literature, s.workspace.root, earlier, app_config=s.app_config, pdf_cache=pdf_cache
        )
    await _record_literature_use(s, calls, usage)
    merged = merge_references(user.references, fresh.references)
    recorded = False
    if fresh.references:
        recorded = _record_references(s, pid, fresh.references, str(usage["idem"]), draft_only)
    combined = ResolvedReferences(
        references=merged,
        pdf_texts={**context.pdf_texts, **fresh.pdf_texts},
        abstracts={**context.abstracts, **fresh.abstracts},
    )
    return {"papers": references_prompt_text(combined), "recorded": recorded}


def _record_references(
    s: ExploreServices, pid: str, fresh: list[Any], idem: str, draft_only: bool
) -> bool:
    with s.workspace.transaction():
        point = s.points.get(pid)
        if point.user_inputs is None or (draft_only and point.status is not PointStatus.DRAFT):
            return False
        refs = merge_references(point.user_inputs.references, fresh)
        inputs = point.user_inputs.model_copy(update={"references": refs})
        patch: dict[str, Any] = {"user_inputs": inputs.model_dump(mode="json")}
        if not _user_edited(s, pid, frozenset({"closest_work"})) and not point.closest_work:
            works = closest_from_references(refs)
            if works:
                patch["closest_work"] = [w.model_dump(mode="json") for w in works]
        s.points.update_fields(pid, patch, actor=Actor.agent("explorer"), idem=idem)
    return True


async def _card_literature(
    s: ExploreServices,
    queries: list[str],
    limit: int,
    card: dict[str, Any] | None = None,
    usage: dict[str, Any] | None = None,
    references: Sequence[str] = (),
    reference_works: Sequence[Mapping[str, Any]] = (),
    cited: Sequence[str] = (),
) -> dict[str, Any]:
    """Step body of a card's / point's novelty lookup (:func:`novelty_lookup`; ``card=None``: the
    queries alone, as before). ``references``: keys of works the user gave with the point (resolved and
    verified): they are looked up and put first in the pool, on top of ``limit``, so the novelty critic
    and the judges always see them (plan §5.2.1). ``reference_works``: the verified records the point
    keeps of them (``WorkRef`` dicts), used for a key no enabled service looks up by id — an OpenReview id,
    which is verified through its title — so such a work is not left out of the pool. ``cited``: keys the
    card's own text quotes. Up to MAX_REFERENCE_WORKS distinct cited works are added, with at most
    MAX_REFERENCE_LOOKUPS key lookups in total. Unknown keys do not count as works."""
    with count_literature_calls() as calls:
        try:
            if card is None:
                found = await cheap_novelty_candidates(
                    s.literature, queries, per_query=CARD_PER_QUERY, limit=limit, metered_searches=METERED_SEARCHES
                )
            else:
                found = await novelty_lookup(s.literature, card, queries, limit=limit)
        except LiteratureError as exc:
            result: dict[str, Any] = {"works": [], "outgoing": [], "errors": {"*": exc.code}}
        else:
            result = {
                "works": [work_summary(w) for w in found.works],
                "outgoing": list(found.outgoing_queries),
                "queries": list(found.sent.values()),
                "errors": dict(found.errors),
                "citation_lookups": list(found.citation_lookups),
                "answered": found.answered,
            }
        supplied: dict[str, dict[str, Any]] = {}
        kept = {str(w["key"]): w for w in reference_works if isinstance(w, Mapping) and w.get("key")}
        given_keys = list(dict.fromkeys(references))[:MAX_REFERENCE_WORKS]
        cited_count = 0
        for attempt, key in enumerate(dict.fromkeys([*given_keys, *cited])):
            if attempt >= MAX_REFERENCE_LOOKUPS or cited_count >= MAX_REFERENCE_WORKS:
                break
            try:
                work = await s.literature.get(key)
            except LookupUnsupported:
                if (ref := kept.get(key)) is None:
                    continue
                summary = _kept_work_summary(ref)
            except LiteratureError:
                continue
            else:
                if work is None:
                    continue
                summary = work_summary(work)
            if summary["key"] not in supplied:
                supplied[summary["key"]] = summary
                if key not in given_keys:
                    cited_count += 1
        if supplied:
            result["works"] = list(supplied.values()) + [w for w in result["works"] if w["key"] not in supplied]
            if given := supplied.keys() & set(references):
                result["user_references"] = sorted(given)
    await _record_literature_use(s, calls, usage)
    return result


def _kept_work_summary(ref: Mapping[str, Any]) -> dict[str, Any]:
    """A stored ``WorkRef`` or a first-pass work in :func:`work_summary` form."""
    return {
        "key": str(ref["key"]),
        "title": ref.get("title") or str(ref["key"]),
        "year": ref.get("year"),
        "venue": ref.get("venue"),
        "cited_by": ref.get("cited_by"),
        "url": ref.get("url"),
        "abstract": ref.get("abstract") or "",
    }


def _reference_works(snap: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The verified works of the references resolved with the point (``WorkRef`` dicts of its snapshot)."""
    refs = (snap.get("user_inputs") or {}).get("references") or []
    return [
        dict(r["work"])
        for r in refs
        if isinstance(r, Mapping)
        and r.get("status") == "resolved"
        and isinstance(r.get("work"), Mapping)
        and r["work"].get("verified")
    ]


def lookup_failed(lit: Mapping[str, Any]) -> bool:
    """True when a recorded literature lookup (the result of :func:`_card_literature`) got no answer at
    all: the lookup itself failed (``errors["*"]``), or no work came back and no search was answered
    while some failed (every source of every query failed: offline, rate-limited, blocked). A lookup
    where at least one search was answered, even with no works, is a valid check. A result recorded
    before ``answered`` existed counts as failed when it has no works and some error."""
    errors = lit.get("errors") or {}
    if errors.get("*"):
        return True
    if lit.get("works"):
        return False
    answered = lit.get("answered")
    if answered is None:
        return bool(errors)
    return int(answered) == 0 and bool(errors)


async def _scan_literature(
    s: ExploreServices,
    text: str,
    year_from: int,
    usage: dict[str, Any] | None = None,
    *,
    language: str | None = None,
    queries: list[str] | None = None,
) -> dict[str, Any]:
    first = next((line.strip() for line in text.splitlines() if line.strip()), text)
    if queries is None:
        queries = build_queries(title=first[:300], problem=text[:2000], max_queries=3, language=language).queries
    sources = ["openalex"] if "openalex" in s.literature.enabled_sources else None
    if sources is not None:
        queries = queries[:METERED_SEARCHES]  # OpenAlex alone: a search costs 10 of 1000 daily credits
    collected: dict[str, Any] = {}
    outgoing: list[str] = []
    errors: dict[str, str] = {}
    with count_literature_calls() as calls:
        for query in queries:
            try:
                res = await s.literature.search(query, limit=25, sources=sources, year_from=year_from)
            except LiteratureError as exc:
                errors[query] = exc.code
                continue
            outgoing.append(res.outgoing_query)
            for w in res.works:
                collected.setdefault(w.key, w)
    await _record_literature_use(s, calls, usage)
    works = list(collected.values())
    top_cited = sorted(works, key=lambda w: (-(w.cited_by or 0), w.key))[: SCAN_WORKS * 3 // 4]
    newest = sorted(works, key=lambda w: (-(w.year or 0), w.key))
    chosen: dict[str, Any] = {w.key: w for w in top_cited}
    for w in newest:
        if len(chosen) >= SCAN_WORKS:
            break
        chosen.setdefault(w.key, w)
    return {"works": [work_summary(w) for w in chosen.values()], "queries": outgoing, "errors": errors}


def _record_findings(
    s: ExploreServices, job_id: str, rnd: int | None, findings: list[dict[str, Any]], idem: str
) -> int:
    events = []
    for k, f in enumerate(findings):
        events.append(
            NewEvent(
                type=xev.MEMORY_FINDING_ADDED,
                actor=Actor.system("explore"),
                subject=job_id,
                data={
                    "text": f["text"],
                    "kind": f["kind"],
                    "job_id": job_id,
                    "round": rnd,
                    "point_id": f.get("point_id"),
                    "data": f.get("data") or {},
                },
                idem=f"{idem}:{k}",
            )
        )
    if events:
        s.workspace.commit(events)
    return len(events)


def _finding(kind: str, *, point_id: str | None = None, **data: Any) -> dict[str, Any]:
    clean = {k: v for k, v in data.items() if v is not None}
    text = finding_text(kind, clean, kind, "en")
    return {"kind": kind, "point_id": point_id, "data": clean, "text": text}


def _create_candidate(s: ExploreServices, payload: dict[str, Any]) -> dict[str, Any]:
    idem = payload["idem"]
    try:
        point = s.points.create_candidate(
            payload["draft"],
            scores=payload["scores"],
            provenance=payload["provenance"],
            actor=Actor.agent("explorer"),
            idem=idem,
        )
    except OrangeError as exc:
        return {"error": exc.code, "message": exc.message}
    failures = pre_gate_failures(
        point.scores, refuted=point.refuted_by is not None, ethics_blocked=bool(point.ethics_block)
    )
    archived = False
    if failures:
        if point.status is PointStatus.CANDIDATE:
            point = s.points.archive(
                point.id,
                ",".join(failures),
                negative_memory=True,
                actor=Actor.agent("explorer"),
                idem=f"{idem}:archive",
            )
        archived = point.status is PointStatus.ARCHIVED
    return {"pid": point.id, "failures": failures, "archived": archived}


def _select_candidates(s: ExploreServices, rnd: int, top_k: int, c: float) -> dict[str, Any]:
    rows = []
    for p in s.points.all():
        if p.status is not PointStatus.CANDIDATE or not passes_ranking_gates(p):
            continue
        rating = my_rating(s.workspace.state, p)
        if rating is not None and rating.answer is RatingAnswer.NOT_WORTH and not p.pinned:
            continue  # the user would not spend a week on it: verified only by hand
        score = ucb_score(s.points.primary_score(p), rnd, p.rounds_unselected, c)
        rows.append((0 if p.pinned else 1, -score, p.id))
    rows.sort()
    return {"selected": [pid for _, _, pid in rows[:top_k]], "considered": len(rows)}


def _apply_selection(s: ExploreServices, selected: list[str], idem: str) -> dict[str, Any]:
    for pid in selected:
        if s.points.get(pid).status is PointStatus.CANDIDATE:
            s.points.transition(
                pid,
                Action.ENQUEUE,
                actor=Actor.system("explore"),
                reason="selected",
                idem=f"{idem}:enqueue:{pid}",
            )
    age_idem = f"{idem}:age"
    s.points.age_candidates(selected, actor=Actor.system("explore"), idem=age_idem)
    aged = []
    for p in s.points.all():
        event = s.workspace.events.get_by_idem(f"{age_idem}:{p.id}")
        if event is not None and event.type == "point.archived":
            aged.append({"pid": p.id, "title": p.title})
    return {"selected": list(selected), "aged_out": aged}


def _verification_queue(s: ExploreServices, limit: int, job_id: str) -> list[str]:
    """Queued points, then points left ``verifying`` by an earlier attempt of this job or by a job
    that ended without finishing them (they are verified again)."""
    queued = [p.id for p in s.points.verification_queue() if not p.flags.failed]
    stranded = [
        p.id
        for p in s.points.all()
        if p.status is PointStatus.VERIFYING
        and not p.flags.failed
        and not p.flags.paused
        and not p.flags.needs_input
        and _owned_elsewhere(s, p, job_id) is None
    ]
    return list(dict.fromkeys([*queued, *stranded]))[:limit]


#: User edits of these fields rule out automatic revision.
_REVISED_FIELDS: frozenset[str] = frozenset(
    {"title", "problem", "hypothesis", "motivation", "method", "claimed_delta", "resources", "validation"}
)


def _user_edited(
    s: ExploreServices, pid: str, fields: frozenset[str] = _REVISED_FIELDS, *, since: int = 0
) -> bool:
    """Whether the user changed one of ``fields`` (default: the card's text, which Orange then never
    revises on its own)."""
    return any(
        e.type == "point.updated"
        and e.subject == pid
        and e.actor.kind == "user"
        and not fields.isdisjoint(e.data.get("patch") or {})
        for e in s.workspace.events.effective_events(since)
    )


def _cited_keys(*texts: str | None) -> list[str]:
    """The work keys a card's text quotes, in order, without duplicates."""
    return list(dict.fromkeys(key for text in texts for _start, _end, key in quoted_keys(text or "")))


def _point_card(p: Any) -> dict[str, Any]:
    """The individual fields rendered by card_text, also compared before applying a revision."""
    return {
        "title": p.title,
        "problem": p.problem,
        "hypothesis": p.hypothesis,
        "motivation": p.motivation,
        "method": p.method,
        "claimed_delta": p.claimed_delta,
        "datasets": list(p.resources.datasets),
        "validation_idea": p.validation.mve_plan,
        "risks": list(p.risks),
    }


def _load_point(s: ExploreServices, pid: str) -> dict[str, Any] | None:
    with s.workspace.transaction():
        if not s.points.exists(pid):
            return None
        p = s.points.get(pid)
        snapshot_seq = s.workspace.events.last_seq
    card = _point_card(p)
    user = p.user_inputs
    rev_pending = revision_pending(p)
    return {
        # what the user gave (plan §5.2.1); keys absent in snapshots recorded before they existed, so
        # replays of those runs keep their step sequence
        "venue": _user_venue(s, user.venue if user else None),
        "references": [w.key for w in closest_from_references(user.references)][:MAX_REFERENCE_WORKS]
        if user
        else [],
        "unresolved_refs": bool(user and any(pending_references(user))),
        "cited": _cited_keys(card_text(card)),
        "id": p.id,
        "snapshot_seq": snapshot_seq,
        **card,
        "status": p.status.value,
        "origin": p.origin.value,
        "needs_input": p.flags.needs_input,
        "paused": p.flags.paused,
        "failed": p.flags.failed,
        "queries": list(p.provenance.search_queries),
        "models": list(p.provenance.models),
        "closest": [w.model_dump(mode="json") for w in p.closest_work],
        "scores": {d.value: sc.model_dump(mode="json") for d, sc in p.scores.items()},
        # scores of an older rubric (or before a pending revision) are not reused: verification judges
        # the card afresh (plan §5.20; revise-point)
        "has_pre_scores": not is_legacy(p) and not rev_pending and all(Dimension(d) in p.scores for d in _DIMS),
        "user_inputs": p.user_inputs.model_dump(mode="json") if p.user_inputs else None,
        "ethics_block": p.ethics_block,
        # recorded experiment evidence (design §6); absent in snapshots recorded before it existed,
        # so replays of those runs keep their step sequence
        "experiment_evidence": _evidence_snapshot(p),
        # stored reasoning reviews / upgrade experiment / pending-revision state (revise-point);
        # absent in snapshots recorded before they existed, so replays keep their step sequence
        "card_digest": card_digest(p),
        "reasoning_check": p.reasoning_check.model_dump(mode="json") if p.reasoning_check else None,
        "reasoning_reviews": [r.model_dump(mode="json") for r in p.reasoning_reviews],
        "upgrade_experiment": p.validation.upgrade_experiment,
        "revision_pending": rev_pending,
        "user_edited": _user_edited(s, pid),
    }


def _evidence_snapshot(p: Any) -> dict[str, Any] | None:
    """What a verification needs of the point's valid evidence (``None`` without any)."""
    evidence = p.experiment_evidence
    if evidence is None or not evidence.valid:
        return None
    return {
        "e_score": evidence.e_score,
        "seeds": evidence.seeds,
        "passes": evidence.passes,
        "rigor_passed": all(evidence.rigor.get(item) is True for item in RigorItem),
        "compared": evidence.compared,
    }


def _user_venue(s: ExploreServices, venue: str | None) -> str | None:
    """The canonical profile id of the venue the user gave with a point, or ``None`` (none given, or a
    venue the registry does not know: nothing to assess)."""
    if not venue:
        return None
    try:
        return s.venues.resolve_id(venue) if s.venues.has(venue) else None
    except OrangeError:
        return None


def _point_answers(s: ExploreServices, pid: str) -> str:
    """The user's answers about the point, with their inbox ids (an assumption may name one as its
    basis: ``prior_answer`` ``Q0003``)."""
    from orange_core.questions import QuestionStatus

    answered = s.questions.list(QuestionStatus.ANSWERED, point_id=pid)
    return "\n".join(f"{q.id} Q: {q.text}\nA: {q.answer}" for q in answered) or "none"


#: Project settings an explorer may name as the basis of a default-parameter assumption.
_ASSUMPTION_SETTINGS = ("mve.wall_clock_hours", "mve.gpu_hours", "points.verify_depth", "venues.systems")


def _assumption_settings(s: ExploreServices) -> str:
    """``key = value`` lines of :data:`_ASSUMPTION_SETTINGS` (the ``config`` bases an explorer can name)."""
    cfg = s.workspace.config
    lines = []
    for key in _ASSUMPTION_SETTINGS:
        section, name = key.split(".", 1)
        value = getattr(getattr(cfg, section), name)
        lines.append(f"{key} = {json.dumps(value, ensure_ascii=False)}")
    return "\n".join(lines)


def config_key_exists(dotted: str) -> bool:
    """``dotted`` names a setting of ``orange.toml`` (``mve.wall_clock_hours``): every segment is a
    field of the section before it. Unknown or partial keys are ``False`` (a ``config`` basis fails closed)."""
    from pydantic import BaseModel

    from orange_core.config import ProjectConfig

    model: Any = ProjectConfig
    parts = [p for p in dotted.strip().split(".") if p]
    if not parts:
        return False
    for i, part in enumerate(parts):
        fields = getattr(model, "model_fields", None)
        if not isinstance(fields, dict) or part not in fields:
            return False
        annotation = fields[part].annotation
        if i == len(parts) - 1:
            return not (isinstance(annotation, type) and issubclass(annotation, BaseModel))
        model = annotation
    return False


def _basis_checked(
    s: ExploreServices, kind: str, ref: str, *, papers: Sequence[str]
) -> tuple[bool, str]:
    """Fail-closed basis check of an agent's assumption against what its call was given: ``paper`` →
    one of ``papers`` (the researcher's papers, the works found for the point); ``config`` → an existing
    ``orange.toml`` key; ``user_note`` → a source of the project briefing; ``prior_answer`` → checked by
    :meth:`QuestionService.record_assumption` (an answered question of this inbox). Returns
    ``(accepted, reason)``."""
    from orange_core.briefing import project_briefing

    ref = ref.strip()
    if kind == "paper":
        wanted = ref.lower().removeprefix("doi:").removeprefix("arxiv:").strip()
        given = {p.lower().removeprefix("doi:").removeprefix("arxiv:").strip() for p in papers if p}
        return (wanted in given, "paper_not_given")
    if kind == "config":
        return (config_key_exists(ref), "unknown_config_key")
    if kind == "user_note":
        sources = set(project_briefing(s.workspace).sources)
        return (ref.split("#", 1)[0].strip() in sources, "unknown_note")
    if kind == "prior_answer":
        return (True, "")
    return (False, "unknown_basis_kind")


def _record_card_assumptions(
    s: ExploreServices,
    pid: str,
    assumptions: list[dict[str, Any]],
    papers: list[str],
    job_id: str | None,
    idem: str,
    stage: str = "verify.complete_card",
) -> dict[str, Any]:
    """Each proposed assumption goes through :meth:`QuestionService.assume_or_ask` (idempotent per
    index). A basis that fails :func:`_basis_checked` is dropped first, so the assumption becomes its
    question (blocking or not by the code rule, plan §5.6; asked with ``stage``: the card draft's
    questions use ``draft.complete_card``). An assumption another job already recorded for the point
    (same text and category — a redraft after an answer proposes it again) is skipped, so it is not
    listed twice. Returns the recorded assumption ids, the questions asked and whether any of them
    blocks."""
    from orange_core.questions import Question

    def same(text: str, category: Any) -> tuple[str, str]:
        return " ".join(text.split()).casefold(), str(getattr(category, "value", category))

    known = {
        same(x.text, x.category) for x in s.questions.list_assumptions(point_id=pid) if x.job_id != job_id
    }
    recorded: list[str] = []
    asked: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []
    for i, raw in enumerate(assumptions):
        a = SourcedAssumption.model_validate(raw)
        if same(a.text, a.category) in known:
            continue
        ok, reason = _basis_checked(s, a.basis_kind, a.basis_ref, papers=papers)
        basis = {"kind": a.basis_kind, "ref": a.basis_ref, "quote": a.quote} if ok else None
        if not ok:
            refused.append({"index": i, "reason": reason})
        result = s.questions.assume_or_ask(
            a.text,
            a.category,
            basis,
            question=a.question,
            why=a.text,
            options=a.options,
            point_id=pid,
            job_id=job_id,
            stage=stage,
            by="explorer",
            idem=f"{idem}:{i}",
        )
        if isinstance(result, Question):
            asked.append({"question_id": result.id, "blocking": result.blocking})
        else:
            recorded.append(result.id)
    return {
        "assumptions": recorded,
        "questions": asked,
        "refused": refused,
        "blocking": any(q["blocking"] for q in asked),
    }


def _ask_point_question(
    s: ExploreServices,
    pid: str,
    needs_input: dict[str, Any],
    job_id: str | None,
    idem: str,
    stage: str = "verify.complete_card",
) -> dict[str, Any]:
    q = s.questions.from_needs_input(
        NeedsInput.model_validate(needs_input),
        point_id=pid,
        job_id=job_id,
        stage=stage,
        asked_by="explorer",
        idem=idem,
    )
    return {"question_id": q.id, "blocking": q.blocking, "text": q.text}


def _fill_card(s: ExploreServices, pid: str, out: dict[str, Any], idem: str) -> dict[str, Any]:
    p = s.points.get(pid)
    patch: dict[str, Any] = {}
    if not p.hypothesis.strip():
        patch["hypothesis"] = out["hypothesis"]
    if not p.method.strip():
        patch["method"] = out["method"]
    if not p.problem.strip() and out.get("problem"):
        patch["problem"] = out["problem"]
    if not p.resources.datasets and out.get("datasets"):
        patch["resources"] = {**p.resources.model_dump(mode="json"), "datasets": out["datasets"]}
    if not p.validation.mve_plan and out.get("validation_idea"):
        patch["validation"] = {**p.validation.model_dump(mode="json"), "mve_plan": out["validation_idea"]}
    if out.get("search_queries"):
        prov = p.provenance.model_dump(mode="json")
        prov["search_queries"] = list(dict.fromkeys([*prov["search_queries"], *out["search_queries"]]))
        patch["provenance"] = prov
    if patch:
        s.points.update_fields(pid, patch, actor=Actor.agent("explorer"), idem=idem)
    return {"filled": sorted(patch)}


def _verification_owner(s: ExploreServices, point: Any) -> str | None:
    """Job that started the point's current verification: the job id prefix of the idempotency key of
    its latest ``start_verify`` event (``<job>:a<n>:...:begin``); ``None`` when unknown."""
    for entry in reversed(point.history):
        if entry.action != Action.START_VERIFY.value:
            continue
        if entry.seq is None:
            return None
        event = next(iter(s.workspace.events.iter_events(entry.seq - 1)), None)
        idem = event.idem if event is not None and event.seq == entry.seq else None
        return idem.split(":", 1)[0] if idem and ":" in idem else None
    return None


def _owned_elsewhere(s: ExploreServices, point: Any, job_id: str) -> str | None:
    """The *other, still active* job verifying ``point`` (``None`` when the verification is this job's
    or was left behind by a job that ended)."""
    owner = _verification_owner(s, point)
    if owner is None or owner == job_id or not s.jobs.exists(owner):
        return None
    return owner if s.jobs.get(owner).state in ACTIVE_STATES else None


def _begin_verification(s: ExploreServices, pid: str, job_id: str, idem: str) -> dict[str, Any]:
    """Take the point for this job and, in the same transaction, the evidence the verification uses:
    evidence cannot be recorded while a point is ``verifying``, so nothing falls in between."""
    with s.workspace.transaction():
        result = _begin_verification_locked(s, pid, job_id, idem)
        if "error" not in result:
            p = s.points.get(pid)
            result |= {"evidence": _evidence_snapshot(p), "evidence_stamp": _evidence_stamp(p)}
        return result


def _begin_verification_locked(s: ExploreServices, pid: str, job_id: str, idem: str) -> dict[str, Any]:
    p = s.points.get(pid)
    if p.status is PointStatus.QUEUED:
        try:
            p = s.points.transition(pid, Action.START_VERIFY, actor=Actor.agent("verifier"), idem=idem) or p
        except InvalidTransition as exc:
            return {"error": exc.reason, "status": p.status.value}
    if p.status is not PointStatus.VERIFYING:
        return {"error": "not_queued", "status": p.status.value}
    owner = _owned_elsewhere(s, p, job_id)
    if owner is not None:
        # another live job is verifying it: running the whole verification again would charge the
        # LLM calls twice and let either job's abort undo the other's work
        return {"error": "already_verifying", "status": p.status.value, "owner": owner}
    return {"status": p.status.value}


def _abort_verification(s: ExploreServices, pid: str, reason: str, idem: str) -> dict[str, Any]:
    p = s.points.get(pid)
    if p.status is PointStatus.VERIFYING:
        s.points.transition(pid, Action.ABORT, actor=Actor.agent("verifier"), reason=reason, idem=idem)
    p = s.points.get(pid)
    failures = sum(
        1 for h in p.history if h.action == Action.ABORT.value and h.reason == "verification_error"
    )
    failed = False
    if reason == "verification_error" and failures >= MAX_VERIFY_FAILURES and not p.flags.failed:
        s.points.set_flag(
            pid, "failed", True, "verification_error", actor=Actor.agent("verifier"), idem=f"{idem}:failed"
        )
        failed = True
    return {"failures": failures, "failed": failed or p.flags.failed}


async def _assess_venue(s: ExploreServices, payload: dict[str, Any]) -> dict[str, Any]:
    """One target's assessment (a durable step: the verdict, with its judgment record, is recorded).
    The target's imported ranks (``~/.orange/venues/imports``) and the project's evaluation basis are
    shown to the judges and kept in ``verdict.record``."""
    from orange_core.clock import utcnow
    from orange_core.venues.assess import assess_point
    from orange_core.venues.errors import VenueAssessmentFailed, VenueNotFound
    from orange_core.venues.ranks import ranks_for_profile
    from orange_core.venues.similarity import venue_scope_similarity

    try:
        entry = s.venues.entry(payload["target"])
    except VenueNotFound:
        return {"error": "venue.not_found"}
    profile = entry.profile
    systems = _basis_systems(payload.get("systems") or [])
    try:
        ranks = ranks_for_profile(profile)
    except (OSError, ValueError):  # an unreadable imports folder never blocks an assessment
        ranks = []
    runtime = _IdemRuntime(s.runtime, payload["idem"])
    extra = [ModelRef.parse(m) for m in payload.get("extra_models") or []]

    def router(role: str) -> list[ModelRef]:
        models = s.router_fn(role)
        return models + [m for m in extra if m not in models]

    attribution = s.attribution(
        "venue_assessor", stage="venue_assess", job_id=payload.get("job_id"), point_id=payload.get("point_id")
    )
    # §5.4 item 2.1: embedding similarity to the venue's recent papers (None without an embedder, in demo
    # mode, offline without a cached answer, …; computed inside this step, so the step sequence is unchanged).
    # Its OpenAlex requests are counted like every other lookup (``budget.literature_used``, stage
    # ``venue_assess``; M0 P1-4 cost baseline).
    with count_literature_calls() as calls, request_metering(attribution, idem=payload.get("idem")):
        try:
            similarity = await venue_scope_similarity(
                profile,
                payload["point"],
                literature=s.literature,
                embedder=s.embedder(),
                today=utcnow().date(),
                demo=s.demo,
            )
        finally:
            await _record_literature_use(
                s,
                calls,
                {
                    "job_id": payload.get("job_id"),
                    "point_id": payload.get("point_id"),
                    "stage": "venue_assess",
                    "card": None,
                    "idem": payload.get("idem"),
                },
            )
    try:
        verdict = await assess_point(
            runtime,
            router,
            payload["point"],
            profile,
            locale=payload["locale"],
            attribution=attribution,
            prompts=s.prompts,
            ranks=ranks,
            systems=systems,
            scope_similarity=similarity,
            layer=entry.layer,
        )
    except (BudgetExceeded, PriceUnknown):
        raise
    except (VenueAssessmentFailed, RuntimeFailure, OrangeError) as exc:
        return {"error": exc.code}
    return {"verdict": verdict.model_dump(mode="json")}


def _user_venue_target(
    s: ExploreServices, text: str, targets: list[dict[str, Any]], configured_first: bool = False
) -> dict[str, Any]:
    """The profile id of the venue the user gave with a point (``{"target": id}``), unless it has no
    profile (``{"target": None}``) or is one of the configured targets already: then ``{"target": None}``
    and, with ``configured_first`` (settings key ``user_venue_first``), ``"configured"``: that target's
    id as configured, which verification assesses first."""
    from orange_core.explore.assess_job import resolve_profile_ref
    from orange_core.venues.save_rule import same_target

    tid = resolve_profile_ref(s.venues, text)
    if tid is None:
        return {"target": None}
    configured = next(
        (str(t.get("id")) for t in targets if same_target(tid, str(t.get("id") or ""))), None
    )
    if configured is not None:
        return {"target": None, "configured": configured} if configured_first else {"target": None}
    return {"target": tid}


class _IdemRuntime:
    """Gives every call an idempotency key ``<prefix>#<n>`` (calls made inside one step, e.g. the venue
    assessor's judges), so each call has its own ledger entry and a re-executed step's calls are
    recognised as second executions (``orange_core.budget.metered``, "Executions")."""

    def __init__(self, inner: Any, prefix: str) -> None:
        self.inner = inner
        self.prefix = prefix
        self.count = 0

    def describe(self) -> dict[str, Any]:
        return self.inner.describe()

    async def run(self, call: AgentCall[Any]) -> AgentResult[Any]:
        self.count += 1
        call = call.model_copy(update={"metadata": {**call.metadata, "idem": f"{self.prefix}#{self.count}"}})
        return await self.inner.run(call)


def _finish_point(s: ExploreServices, pid: str, payload: dict[str, Any]) -> dict[str, Any]:
    # A run cannot be voided between the validity check and the transition.
    with s.workspace.transaction():
        return _finish_point_locked(s, pid, payload)


def _finish_point_locked(s: ExploreServices, pid: str, payload: dict[str, Any]) -> dict[str, Any]:
    idem = payload["idem"]
    kind = payload.get("evidence_type", "reasoning")
    p = s.points.get(pid)
    if p.status is PointStatus.VERIFYING and p.validation.kind.value != kind:
        validation = {**p.validation.model_dump(mode="json"), "kind": kind}
        s.points.update_fields(
            pid, {"validation": validation}, actor=Actor.agent("verifier"), idem=f"{idem}:plan"
        )
    p = s.points.get(pid)
    if payload.get("search_queries") and not p.provenance.search_queries:
        # the literature scout's keyword queries become the point's own (shown with the point, reused
        # by a later verification instead of a new expansion)
        prov = {**p.provenance.model_dump(mode="json"), "search_queries": list(payload["search_queries"])}
        s.points.update_fields(pid, {"provenance": prov}, actor=Actor.agent("literature_scout"), idem=f"{idem}:queries")
        p = s.points.get(pid)
    closest = payload.get("closest_work")  # absent in payloads recorded before it existed
    if (
        closest is not None
        and p.status is PointStatus.VERIFYING
        and not _user_edited(s, pid, frozenset({"closest_work"}))
        and (p.origin is Origin.AGENT or not p.closest_work)
    ):
        # the card shows the works this verification compared it with, not those of an earlier search;
        # works the user gave or chose stay
        s.points.update_fields(
            pid, {"closest_work": closest}, actor=Actor.agent("novelty_critic"), idem=f"{idem}:closest"
        )
        p = s.points.get(pid)
    outcome = payload["outcome"]
    reason = payload.get("reason")
    evidence_type: EvidenceType | None = EvidenceType(kind)
    evidence = p.experiment_evidence
    unusable = (
        evidence is None or not evidence.valid or not evidence.passes
        if kind == "experiment"
        else evidence is not None and not evidence.valid
    )
    stamp = payload.get("evidence_stamp")  # absent in payloads recorded before it existed
    evidence_changed = unusable if stamp is None else _evidence_stamp(p) != stamp
    if unusable:
        gone = "evidence_run_void"
        if evidence is not None and evidence.card_changed and not evidence.void_runs:
            gone = "evidence_card_changed"
        if kind == "experiment":
            evidence_type = None
        parts = (reason or "").split(",")
        codes = set(parts) - {"mve_fallback_reasoning"}
        if outcome == PointStatus.REJECTED.value:
            if codes == {"evidence_refuted"}:
                outcome, reason = PointStatus.INCONCLUSIVE.value, gone
            elif "evidence_refuted" in codes:
                reason = ",".join(part for part in parts if part != "evidence_refuted")
        elif kind == "experiment" or (evidence_changed and payload.get("verdicts")):
            # verified or below_bar was decided by verdicts made with the evidence that is gone
            outcome, reason = PointStatus.INCONCLUSIVE.value, gone
    if p.status is PointStatus.VERIFYING:
        s.points.finish_verification(
            pid,
            outcome,
            evidence_type=evidence_type,
            scores=payload.get("scores") or None,
            reasoning_check=payload.get("check"),
            reasoning_reviews=payload.get("reviews") or None,
            refuted_by=payload.get("refuted_by"),
            # verdicts made with evidence that has changed since are not worth keeping
            verdicts=None if evidence_changed else payload.get("verdicts") or None,
            upgrade_experiment=payload.get("upgrade") or None,
            reason=reason,
            actor=Actor.agent("verifier"),
            idem=idem,
        )
        _outdate_changed_profiles(s, pid)
    outdated = kind == "reasoning" and check_outdated(s.points.get(pid))
    return {"outcome": outcome, "reason": reason, "outdated": outdated}


def _write_report(s: ExploreServices, job_id: str, payload: dict[str, Any], idem: str) -> str:
    from orange_core.explore.direction import atomic_write_text

    rel = report_relpath(job_id)
    text = render_explore_report(
        s,
        job_id,
        outcome=payload["outcome"],
        reason=payload.get("reason"),
        rounds=payload.get("rounds", 0),
        dropped=payload.get("dropped", []),
        locale=payload["locale"],
        started_at=payload.get("started_at"),
        finished_at=payload.get("finished_at"),
    )
    atomic_write_text(s.workspace.root / rel, text)
    points = (
        _job_counts(s, job_id)["points_added"]
        if payload.get("kind", "explore") == "explore"
        else payload.get("points", 0)
    )
    s.workspace.commit(
        NewEvent(
            type=xev.REPORT_GENERATED,
            actor=Actor.agent("reporter"),
            subject=job_id,
            data={
                "path": rel,
                "sha256": sha256_text(text),
                "job_id": job_id,
                "points": points,
                "kind": payload.get("kind", "explore"),
            },
            idem=idem,
        )
    )
    return rel


def report_stopped_job(
    s: ExploreServices, job_id: str, *, outcome: str = "cancelled", reason: str = "user"
) -> str | None:
    """What the pipeline's own handler writes before its state change, for an exploration, a writing or
    a review job that was stopped outside its pipeline (the server cancels or pauses a job that waits
    for an answer, or is paused, by stopping its run, so the pipeline's handlers never run). The server
    calls it *before* it writes the job's state (ARCHITECTURE.md §6). ``outcome``: ``cancelled`` — the
    report and a final ``job.progress`` with phase ``done``; ``paused`` — a ``job.progress`` with phase
    ``paused`` (and, for an exploration, its report, as the pipeline's pause handler writes). A pause
    is recorded once per attempt (a job paused, resumed and paused again gets both). Not for workflows
    (reads the clock). Returns the report path (``None`` for other job kinds and pauses without one)."""
    from orange_core.clock import utcnow

    if not s.jobs.exists(job_id):
        return None
    job = s.jobs.get(job_id)
    prefix = f"{job_id}:a{job.resumes}:stopped"
    if outcome == "paused" and job.kind.value != "explore":
        if job.kind.value in ("write", "review", "cite_support"):
            progress = {**(job.progress or {}), "phase": "paused", "agents": [], "verdict": "paused"}
            _write_progress(s, job_id, progress, f"{prefix}:progress:paused")
        return None
    if job.kind.value == "write":
        from orange_core.papers.writing import report_stopped_write_job  # the writing job imports this module

        return report_stopped_write_job(s, job_id, outcome=outcome)
    if job.kind.value == "review":
        from orange_core.papers.reviewing import report_stopped_review_job  # it imports this module

        return report_stopped_review_job(s, job_id, outcome=outcome)
    if job.kind.value == "cite_support":
        from orange_core.papers.cite_support_job import report_stopped_cite_support_job

        return report_stopped_cite_support_job(s, job_id, outcome=outcome)
    if job.kind.value == "verify":
        if outcome == "cancelled":
            _release_verify_queue(s, job_id)
        return None
    if job.kind.value != "explore":
        return None
    payload = {
        "outcome": outcome,
        "reason": reason,
        "rounds": job.rounds_completed,
        "dropped": [],
        "locale": s.workspace.config.locale.agent_language,
        "finished_at": utcnow().isoformat(),
        "kind": "explore",
    }
    rel = _write_report(s, job_id, payload, f"{prefix}:report:{outcome}")
    phase = "done" if outcome == "cancelled" else "paused"
    progress = {**(job.progress or {}), **_job_counts(s, job_id), "phase": phase, "agents": [], "verdict": phase}
    _write_progress(s, job_id, progress, f"{prefix}:progress:{outcome}")
    return rel


#: Actions by which a point enters the verification queue.
_QUEUE_ACTIONS: frozenset[str] = frozenset(
    {Action.ENQUEUE.value, Action.REQUEST_VERIFY.value, Action.RETRY.value, Action.RECHECK.value}
)
#: Status transitions that keep a point inside the same verification queue entry.
_IN_QUEUE_ACTIONS: frozenset[str] = frozenset({Action.START_VERIFY.value, Action.ABORT.value})


def _job_point_ids(params: Mapping[str, Any] | None) -> list[str]:
    """Point ids named in a job's ``params`` (accepting older ``ids`` as well as ``point_ids``)."""
    raw = (params or {}).get("point_ids") or (params or {}).get("ids") or []
    return list(dict.fromkeys(p for p in raw if isinstance(p, str) and p))


#: States where an exploration is mid-attempt and keeps the ``verify_mode`` captured at start.
_MID_ATTEMPT_EXPLORE_STATES: frozenset[JobState] = frozenset(
    {JobState.RUNNING, JobState.WAITING_INPUT, JobState.ORPHANED}
)


def _exploration_verifies_queue(s: ExploreServices, job: Any) -> bool:
    """Whether active exploration ``job`` will verify queued points on its own."""
    if job.kind is not JobKind.EXPLORE or job.state not in ACTIVE_STATES:
        return False
    if job.state in _MID_ATTEMPT_EXPLORE_STATES:
        recorded = (job.progress or {}).get("verify_mode")
        if recorded in ("auto", "manual"):
            return recorded == "auto"
    return s.workspace.config.points.verify_mode == "auto"


def _cancel_dequeue_source(
    point_events: Sequence[Event],
    job_id: str,
    *,
    named: bool,
    cancelled_seq: int | None,
) -> tuple[int, PointStatus] | None:
    """Return ``(queued_seq, prior_status)`` when cancelling verify job ``job_id`` should dequeue
    the point whose events are ``point_events``, else ``None``.

    A queued, unfinished point returns to its pre-queue status when its current queue stay was
    entered by (a) ``job_id`` itself, or (b) a user request (``actor.kind == "user"``) while
    ``job_id`` names it in its ``point_ids`` (and the request predates ``job_id``'s cancellation,
    if ``job_id`` is already terminal). Points already finished by ``job_id``, points that left
    the queue afterwards (except an archive/restore round trip back to ``queued``), purged points,
    and points queued by Orange itself (``verify_mode = "auto"``, an exploration, another job, an
    agent) return ``None``.
    """
    last_queue: Event | None = None
    left_after = False
    archived_while_queued = False
    for event in point_events:
        if event.type == "point.transitioned":
            action = event.data.get("action")
            if action == Action.FINISH_VERIFY.value and _idem_attempt(event.idem, job_id) is not None:
                return None
            if action in _QUEUE_ACTIONS and event.data.get("to") == PointStatus.QUEUED.value:
                last_queue = event
                left_after = False
                archived_while_queued = False
            elif action not in _IN_QUEUE_ACTIONS:
                left_after = True
                archived_while_queued = False
        elif event.type == "point.archived":
            if event.data.get("from") == PointStatus.ARCHIVED.value:
                continue  # a new reason or a block for a point that is archived already
            archived_while_queued = last_queue is not None and not left_after
            left_after = True
        elif event.type == "point.restored":
            if archived_while_queued and event.data.get("to") == PointStatus.QUEUED.value:
                left_after = False
            else:
                left_after = True
            archived_while_queued = False
        elif event.type == "point.purged":
            last_queue = None
            left_after = True
            archived_while_queued = False
    if last_queue is None or left_after:
        return None
    if cancelled_seq is not None and last_queue.seq > cancelled_seq:
        return None
    queued_by_this_job = _idem_attempt(last_queue.idem, job_id) is not None
    queued_by_user = named and last_queue.actor.kind == "user"
    if not (queued_by_this_job or queued_by_user):
        return None
    try:
        prior = PointStatus(last_queue.data.get("from"))
    except ValueError:
        return None
    if prior not in QUEUEABLE_STATUSES:
        return None
    return last_queue.seq, prior


def _stale_before(events: Iterable[Event], point: ResearchPoint, seq: int) -> tuple[bool, list[str]]:
    """The ``stale`` flag and its reasons just before event ``seq``: queuing the point cleared them.
    Without an edit that ``point`` has undone since."""
    prior = project_point(events, point.id, before_seq=seq)
    if prior is None or not prior.flags.stale:
        return False, []
    reasons = list(prior.flags.stale_reasons)
    if edit_undone(point) and EDITED_AFTER_VERIFICATION in reasons:
        reasons.remove(EDITED_AFTER_VERIFICATION)
        return bool(reasons), reasons
    return True, reasons


def _release_verify_queue(s: ExploreServices, job_id: str) -> list[str]:
    """Return every queued, unfinished point of cancelled verify job ``job_id`` back to the status
    (and ``stale`` flag / reasons) it had before being queued, when (a) ``job_id`` queued it itself
    or (b) ``job_id`` names it in ``point_ids`` and its last queuing request was made by the user.

    Points queued by Orange itself (``verify_mode = "auto"``, an exploration, another job, an agent)
    stay queued even when ``job_id`` names them; points another live verify job names or is
    verifying, or that a live exploration whose verify mode consumes the queue will verify, are not
    dequeued; explorations and other job kinds are untouched. Reads the effective event log at most
    once per release. Idempotent per ``(job_id, point_id)`` so double cancellation or a crash midway
    never writes twice."""
    with s.workspace.transaction():
        if not s.jobs.exists(job_id):
            return []
        record = s.workspace.state.jobs.get(job_id)
        if record is None or record.kind != JobKind.VERIFY.value:
            return []

        active_pids = {
            p.id
            for p in s.workspace.state.points.values()
            if p.status in (PointStatus.QUEUED, PointStatus.VERIFYING)
        }
        if not active_pids:
            return []

        named_pids = _job_point_ids(record.params)
        named_set = set(named_pids)
        queued_by_job: list[str] = []
        started_by_job: list[str] = []
        cancelled_seq: int | None = None
        point_events: dict[str, list[Event]] = {}
        run_void_events: list[Event] = []
        start_verify_owner: dict[str, str | None] = {}

        for event in s.workspace.events.effective_events(0):
            etype = event.type
            if (
                event.seq > record.created_seq
                and event.subject == job_id
                and etype == "job.state_changed"
                and event.data.get("to") == JobState.CANCELLED.value
            ):
                cancelled_seq = event.seq
                continue
            if etype == "run.marked":
                if event.data.get("mark") == "void":
                    run_void_events.append(event)
                continue
            pid = event.subject or (event.data.get("display_id") if etype == "point.created" else None)
            if not isinstance(pid, str) or pid not in active_pids:
                continue
            if etype.startswith("point."):
                point_events.setdefault(pid, []).append(event)
            if etype == "point.transitioned":
                action = event.data.get("action")
                if action == Action.START_VERIFY.value:
                    idem = event.idem
                    start_verify_owner[pid] = idem.split(":", 1)[0] if idem and ":" in idem else None
                if event.seq > record.created_seq and _idem_attempt(event.idem, job_id) is not None:
                    if action == Action.START_VERIFY.value and pid not in started_by_job:
                        started_by_job.append(pid)
                    elif (
                        action in _QUEUE_ACTIONS
                        and event.data.get("to") == PointStatus.QUEUED.value
                        and pid not in queued_by_job
                    ):
                        queued_by_job.append(pid)

        candidates = [
            pid
            for pid in dict.fromkeys([*queued_by_job, *started_by_job, *named_pids])
            if pid in active_pids
        ]
        if not candidates:
            return []

        other_live_pids: set[str] = set()
        exploration_verifies = False
        for other in s.jobs.list():
            if other.id == job_id or other.state not in ACTIVE_STATES:
                continue
            if other.kind is JobKind.VERIFY:
                other_live_pids.update(_job_point_ids(other.params))
            elif _exploration_verifies_queue(s, other):
                exploration_verifies = True

        released: list[str] = []
        for pid in candidates:
            abort_idem = f"{job_id}:cancel_abort:{pid}"
            dequeue_idem = f"{job_id}:cancel_dequeue:{pid}"
            if not s.points.exists(pid):
                continue
            point = s.points.get(pid)
            if point.status is PointStatus.VERIFYING:
                if start_verify_owner.get(pid) != job_id:
                    continue
                s.points.transition(
                    pid,
                    Action.ABORT,
                    actor=Actor.system("verify"),
                    reason="verify_cancelled",
                    idem=abort_idem,
                )
                point = s.points.get(pid)
            if s.workspace.events.get_by_idem(dequeue_idem) is not None:
                continue
            if point.status is not PointStatus.QUEUED:
                continue
            if pid in other_live_pids or (exploration_verifies and not point.flags.failed):
                continue
            pid_events = point_events.get(pid, ())
            source = _cancel_dequeue_source(
                pid_events,
                job_id,
                named=pid in named_set,
                cancelled_seq=cancelled_seq,
            )
            if source is None:
                continue
            queued_seq, prior_status = source
            replay_events: Iterable[Event] = (
                heapq.merge(pid_events, run_void_events, key=lambda e: e.seq)
                if run_void_events
                else pid_events
            )
            restore_stale, stale_reasons = _stale_before(replay_events, point, queued_seq)
            s.points.transition(
                pid,
                Action.DEQUEUE,
                actor=Actor.system("verify"),
                reason="verify_cancelled",
                idem=dequeue_idem,
                queued_from=prior_status,
                restore_stale=restore_stale,
                stale_reasons=stale_reasons,
            )
            released.append(pid)
        return released


def _cancel_job(s: ExploreServices, job_id: str, idem: str) -> None:
    try:
        s.questions.cancel_open("job_cancelled", Actor.system("explore"), job_id=job_id)
    except OrangeError as exc:  # pragma: no cover - defensive
        log.warning("could not cancel the questions of %s: %s", job_id, exc.code)
    _release_verify_queue(s, job_id)
    _set_job_state(s, job_id, JobState.CANCELLED.value, "user", None, idem)


# ============================================================================================
# run context
# ============================================================================================


@dataclass
class _Acc:
    """Everything the pipeline learned so far (built only from step results)."""

    rounds: int = 0
    points_added: list[str] = field(default_factory=list)
    points_verified: list[str] = field(default_factory=list)
    negative: list[str] = field(default_factory=list)
    """Points created this run and archived at once (failed pre-gates)."""
    outcomes: dict[str, str] = field(default_factory=dict)
    dropped: list[dict[str, Any]] = field(default_factory=list)
    added_count: int = 0
    dropped_count: int = 0
    idle_rounds: int = 0
    question_ids: list[str] = field(default_factory=list)
    verdicts: list[str] = field(default_factory=list)
    stop_reason: str | None = None
    started_at: str | None = None
    settings: dict[str, Any] = field(default_factory=dict)


class _Run:
    def __init__(self, ctx: JobContext, s: ExploreServices, job_id: str, kind: str) -> None:
        self.ctx = ctx
        self.s = s
        self.job_id = job_id
        self.kind = kind
        self.attempt = 0
        self.has_job = False
        self.acc = _Acc()
        self.max_rounds = 0
        self.round = 0

    @property
    def prefix(self) -> str:
        return f"{self.job_id}:a{self.attempt}"

    def idem(self, *parts: Any) -> str:
        return ":".join([self.prefix, *(str(p) for p in parts)])

    async def step(self, name: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
        return await self.ctx.step(name, fn, *args, **kwargs)

    async def start(self) -> dict[str, Any]:
        info = await self.step(f"{self.kind}:start", _start_job, self.s, self.job_id)
        self.attempt = int(info["attempt"])
        self.has_job = bool(info["has_job"])
        return info

    @property
    def locale(self) -> str:
        return str(self.acc.settings.get("locale") or "en")

    async def set_state(
        self, name: str, state: JobState, reason: str | None = None, error: str | None = None
    ) -> None:
        if self.has_job:
            await self.step(
                name, _set_job_state, self.s, self.job_id, state.value, reason, error, self.idem(name)
            )

    async def progress(
        self,
        name: str,
        phase: str,
        *,
        agents: Sequence[dict[str, Any]] = (),
        verdict: str = "continue",
        extra: Mapping[str, Any] | None = None,
    ) -> None:
        """Record a ``job.progress`` event. ``phase`` is a stable key (:data:`PROGRESS_PHASES`,
        clients render ``explore.phase.<phase>``). ``extra``: JSON data of the job kind added to the
        progress (the ``draft`` job's created points, duplicates and outcomes)."""
        if not self.has_job:
            return
        acc = self.acc
        data = {
            "round": self.round,
            "max_rounds": self.max_rounds,
            "phase": phase,
            "agents": list(agents),
            "points_added": acc.added_count,
            "points_dropped": acc.dropped_count,
            "rounds_completed": acc.rounds,
            "idle_rounds": acc.idle_rounds,
            "verdict": verdict,
            **(extra or {}),
        }
        if self.kind == "explore" and "verify_mode" in acc.settings:
            data.setdefault("verify_mode", acc.settings["verify_mode"])
        await self.step(
            f"{name}:progress:{phase}",
            _write_progress,
            self.s,
            self.job_id,
            data,
            self.idem(name, "progress", phase),
        )

    async def control(self, name: str) -> None:
        await self.ctx.checkpoint()
        control = await self.step(name, _control, self.s, self.job_id)
        if control == "pause":
            raise JobPaused("pause requested")
        if control == "cancel":
            raise JobCancelled("cancel requested")

    async def stop_if_cancelled(self, name: str) -> None:
        """Between the paid stages of a round: a cancel request stops here. A pause does not, because the
        cards of an unfinished round are not recorded and would be paid for again; it is honoured as soon
        as the round's candidates exist (:meth:`control`)."""
        if not self.acc.settings.get("stage_cancel"):
            return
        if await self.step(name, _control, self.s, self.job_id) == "cancel":
            raise JobCancelled("cancel requested")

    async def stop_verify_if_cancelled(self, name: str) -> None:
        """Between the paid stages of a verification job: honour a cancel request instead of paying
        the remaining calls."""
        if not self.acc.settings.get("verify_stage_cancel"):
            return
        if await self.step(name, _control, self.s, self.job_id) == "cancel":
            raise JobCancelled("cancel requested")

    def agent(self, role: str, activity: str, **args: str | int) -> dict[str, Any]:
        """One ``agents[]`` entry of ``job.progress``: ``{role, activity, activity_key, args}``.

        ``activity_key`` is a stable key (:data:`ACTIVITY_KEYS`); clients render the message
        ``explore.activity.<activity_key>`` with ``args`` (JSON scalars) in the UI language.
        ``activity`` is the same text in the agent language, kept as a fallback for older clients and
        for logs."""
        clean = {k: v for k, v in args.items() if isinstance(v, str | int) and not isinstance(v, bool)}
        return {
            "role": role,
            "activity": t(f"explore.activity.{activity}", self.locale, **clean),
            "activity_key": activity,
            "args": clean,
        }

    async def findings(self, name: str, rnd: int | None, items: list[dict[str, Any]]) -> None:
        if items:
            await self.step(name, _record_findings, self.s, self.job_id, rnd, items, self.idem(name))

    async def llm(self, name: str, spec: LlmSpec) -> dict[str, Any]:
        if spec.prompt_id == "judge.defect_check":
            return await self.step(name, _optional_verification_call, self.s, spec)
        return await self.step(name, _llm_step, self.s, spec)

    def spec(
        self,
        name: str,
        role: str,
        prompt_id: str,
        vars: dict[str, Any],
        output: type[BaseModel],
        stage: str,
        **kw: Any,
    ) -> LlmSpec:
        # the retrieval language comes from the recorded settings step (a replay reads the same value)
        kw.setdefault("retrieval_language", self.acc.settings.get("retrieval_language"))
        return LlmSpec(
            role=role,
            prompt_id=prompt_id,
            vars=vars,
            output_type=output,
            stage=stage,
            idem=self.idem(name),
            job_id=self.job_id,
            **kw,
        )


async def _guard(run: _Run, body: Any, make_result: Any) -> Any:
    """Run ``body`` and turn pause / cancel / budget / domain errors into results and job states.

    Here and at every other state change, the job's report and final ``job.progress`` are written
    *before* its state changes: a client that sees the new state sees its progress too."""
    try:
        return await body()
    except _Blocked as blocked:
        await run.progress(f"{run.kind}:blocked", "blocked", verdict="blocked")
        if blocked.reason in _FATAL_BLOCKS:
            code = _FATAL_BLOCKS[blocked.reason]
            await run.set_state(f"{run.kind}:blocked", JobState.FAILED, blocked.reason, code)
        elif run.kind == "explore":
            # nothing is waiting any more (the question was cancelled): resuming asks again
            await run.set_state(f"{run.kind}:blocked", JobState.PAUSED, f"blocked:{blocked.reason}")
        else:
            await run.set_state(f"{run.kind}:blocked", JobState.COMPLETED, blocked.reason)
        return make_result("blocked", blocked.reason, question_ids=blocked.question_ids)
    except JobCancelled:
        if run.has_job:
            if run.kind == "explore":
                # the points found before the cancel keep their summary
                await _report(run, "cancelled", "user")
            await run.progress(f"{run.kind}:cancelled", "done", verdict="done")
            await run.step(f"{run.kind}:cancelled", _cancel_job, run.s, run.job_id, run.idem("cancelled"))
        return make_result("cancelled", "user")
    except (JobPaused, BudgetExceeded) as exc:
        reason = "budget" if isinstance(exc, BudgetExceeded) else "user"
        if run.kind == "explore" and run.has_job:
            await _report(run, "paused", reason)
        await run.progress(f"{run.kind}:paused", "paused", verdict="paused")
        await run.set_state(f"{run.kind}:paused", JobState.PAUSED, reason)
        return make_result("paused", reason)
    except OrangeError as exc:
        log.warning("%s job %s failed: %s (%s)", run.kind, run.job_id, exc.code, exc.message)
        await run.set_state(f"{run.kind}:failed", JobState.FAILED, exc.code, exc.message[:500])
        return make_result("failed", exc.code)


async def _report(run: _Run, outcome: str, reason: str | None) -> str:
    acc = run.acc
    finished = (await run.ctx.now()).isoformat()
    payload = {
        "outcome": outcome,
        "reason": reason,
        "rounds": acc.rounds,
        "dropped": acc.dropped,
        "locale": run.locale,
        "started_at": acc.started_at,
        "finished_at": finished,
        "points": len(acc.points_added),
        "kind": run.kind,
    }
    path = await run.step(
        f"{run.kind}:report:{outcome}", _write_report, run.s, run.job_id, payload, run.idem("report", outcome)
    )
    # the counters of the last job.progress are the report's (all attempts, verification-time archives)
    counts = await run.step(f"{run.kind}:report:{outcome}:counts", _job_counts, run.s, run.job_id)
    acc.added_count = int(counts["points_added"])
    acc.dropped_count = int(counts["points_dropped"])
    return path


def _job_counts(s: ExploreServices, job_id: str) -> dict[str, int]:
    from orange_core.explore.report import job_outcome_counts

    counts = job_outcome_counts(s, job_id)
    return {"points_added": counts["points_added"], "points_dropped": counts["points_dropped"]}


# ============================================================================================
# direction: analyze / scan / wait
# ============================================================================================


async def _wait_question(run: _Run, qid: str, name: str) -> dict[str, Any] | None:
    """Answer state of ``qid``; waits durably (job ``waiting_input``) while it is open. The job is
    registered as a waiter of the question first (the question may have been asked by another job),
    so the answer is delivered to it."""
    state = await run.step(f"{name}:check", _question_state, run.s, qid)
    if state is None or state["status"] == "cancelled":
        return None
    if state["status"] == "answered":
        return state
    if run.has_job and run.job_id not in (state.get("job_ids") or []):
        await run.step(f"{name}:join", _join_question, run.s, qid, run.job_id, run.idem(name, "join"))
    await run.progress(
        name,
        "waiting",
        agents=[run.agent("direction_clarifier", "waiting", question_id=qid)],
        verdict="blocked",
    )
    await run.set_state(f"{name}:waiting", JobState.WAITING_INPUT, f"question:{qid}")
    answer = await run.ctx.wait_for_answer(qid)
    if answer is None:
        return None
    await run.set_state(f"{name}:resumed", JobState.RUNNING)
    return {"status": "answered", "answer": answer.answer, "option_index": answer.option_index}


async def _ensure_question(run: _Run, item: str, name: str, unclear_answer: str | None = None) -> str | None:
    """Id of the scope / clarification question to wait for: a cancelled or missing one is asked
    again (``DirectionService.reask_question``) instead of blocking the direction for good."""
    s = run.s
    return await run.step(
        name,
        lambda: s.direction.reask_question(
            item,
            job_id=run.job_id if run.has_job else None,
            locale=run.locale,
            idem=run.idem(name),
            unclear_answer=unclear_answer,
        ),
    )


async def _analyze(
    run: _Run, text: str, sha: str, name: str, *, only_current: bool = False
) -> dict[str, Any]:
    """Clarifier checklist → ``direction.analyzed`` (+ questions). Returns ``{kind, missing,
    questions}`` or ``{needs_input: qid}``; with ``only_current`` (the analyze job) nothing is
    recorded when the direction text changed meanwhile (``{superseded: True}``) or was analysed
    already (the earlier analysis is returned)."""
    s = run.s
    clar = await run.step(f"{name}:context", lambda: s.direction.clarifications_text())
    res = await run.llm(
        f"{name}:llm",
        run.spec(
            f"{name}:llm",
            "direction_clarifier",
            "direction_clarifier.analyze",
            {"direction": text, "clarifications": clar},
            DirectionAnalysis,
            "direction",
            allow_needs_input=True,
        ),
    )
    if res.get("error"):
        raise _StepFailed(f"direction analysis failed: {res['error']['code']}", details=res["error"])
    if res.get("needs_input"):
        ni = res["needs_input"]
        q = await run.step(
            f"{name}:ask",
            lambda: (
                s.direction.ask_note(
                    ni["question"],
                    ni["why"],
                    ni.get("options") or [],
                    ni.get("category") or "other",
                    job_id=run.job_id if run.has_job else None,
                    idem=run.idem(name, "ask"),
                ).id
            ),
        )
        return {"needs_input": q}
    out = res["output"]
    return await run.step(
        f"{name}:record",
        lambda: s.direction.record_analysis(
            out["checklist"],
            text_sha256=sha,
            summary=out.get("summary"),
            job_id=run.job_id if run.has_job else None,
            locale=run.locale,
            idem=run.idem(name, "analyzed", sha[:12]),
            only_current=only_current,
        ),
    )


async def _scan(run: _Run, text: str, sha: str, name: str) -> dict[str, Any]:
    """Deterministic retrieval + LLM synthesis → ``scan.md``, scope question, ``direction.scanned``."""
    s = run.s
    now = await run.ctx.now()
    await run.progress(name, "scanning", agents=[run.agent("direction_clarifier", "scanning")])
    st = run.acc.settings
    retrieval = st.get("retrieval_language")
    first = next((line.strip() for line in text.splitlines() if line.strip()), text)
    # When the direction is written in Chinese while the sources are searched in English and this is a
    # durable job with a routed scout, ask the literature scout for English keyword queries first — as
    # the verify expansion does. The few English words of such a text (data sets, tools, hardware) are no
    # description of its topic: "electricity insects airlines" finds nothing about concept drift. Otherwise
    # build_queries falls back to all terms (step 4) so the scan still retrieves something.
    scan_queries: list[str] | None = None
    base = build_queries(title=first[:300], problem=text[:2000], max_queries=3, language=retrieval).queries
    if (
        retrieval is not None
        and normalize_locale(retrieval) == "en"
        and st.get("query_expansion")
        and run.has_job
        and (
            not any(not contains_cjk(q) for q in base)
            or (bool(st.get("scan_terms_for_cjk")) and mainly_cjk(text))
        )
    ):
        try:
            terms = await run.llm(
                f"{name}:terms",
                run.spec(
                    f"{name}:terms",
                    "literature_scout",
                    "literature_scout.search_terms",
                    {"card": card_text({"title": first[:300], "problem": text[:2000]})},
                    SearchTerms,
                    "scan",
                    language=retrieval,
                ),
            )
        except (BudgetExceeded, PriceUnknown):
            raise
        except OrangeError as exc:
            terms = {"error": {"code": exc.code, "message": str(exc)}}
        expanded = expansion_queries(terms.get("output"), language=retrieval)
        if expanded:
            scan_queries = expanded
        elif terms.get("error"):
            log.info("search-term expansion of the direction scan failed: %s", terms["error"].get("code"))
    lit = await run.step(
        f"{name}:literature",
        _scan_literature,
        s,
        text,
        now.year - 3,
        usage=_literature_usage(run, f"{name}:literature", "scan"),
        language=retrieval,
        queries=scan_queries,
    )
    works = lit["works"]
    allowed = {w["key"] for w in works}
    targets = ", ".join(t["id"] for t in run.acc.settings.get("targets", [])) or "none given"
    res = await run.llm(
        f"{name}:synthesis",
        run.spec(
            f"{name}:synthesis",
            "direction_clarifier",
            "direction_clarifier.scan_synthesis",
            {"direction": text, "works": works_text(works), "targets": targets},
            ScanSynthesis,
            "scan",
        ),
    )
    if res.get("error"):
        raise _StepFailed(f"domain scan synthesis failed: {res['error']['code']}", details=res["error"])
    out = res["output"]
    subs = []
    dropped: list[str] = []
    marker = t("explore.scrubbed_reference", run.locale)
    for sub in out["subdirections"]:
        named = {k: match_key(str(k).strip(), allowed) for k in sub.get("key_works") or []}
        keys = list(dict.fromkeys(known for known in named.values() if known is not None))
        dropped += [k for k, known in named.items() if known is None]
        summary, scrubbed = scrub_keys(str(sub.get("summary") or ""), allowed, marker)
        dropped += scrubbed
        subs.append({**sub, "key_works": keys, "summary": summary})
    overview, scrubbed = scrub_keys(str(out.get("overview") or ""), allowed, marker)
    dropped += scrubbed
    if dropped:
        log.info("scan: dropped %d work key(s) that were not retrieved: %s", len(dropped), dropped)
    return await run.step(
        f"{name}:record",
        lambda: s.direction.record_scan(
            subs,
            text_sha256=sha,
            job_id=run.job_id if run.has_job else None,
            queries=lit["queries"],
            works=works,
            dropped_keys=list(dict.fromkeys(dropped)),
            overview=overview,
            locale=run.locale,
            idem=run.idem(name, "scanned", sha[:12]),
        ),
    )


async def _direction_gate(run: _Run) -> dict[str, Any]:
    """Make sure the direction is analysed, clarified (detailed) or narrowed to sub-directions
    (coarse) before layer 1. Raises :class:`_Blocked` when it cannot continue."""
    s = run.s
    d = await run.step("dir:read", _read_direction, s)
    if not (d["text"] or "").strip() or not d["sha"]:
        raise _Blocked("direction_missing")
    text, sha = d["text"], d["sha"]
    kind = d["kind"] if d["analyzed"] else None
    questions = dict(d["clarification_questions"]) if d["analyzed"] else {}
    if kind is None:
        await run.progress("dir", "clarifying", agents=[run.agent("direction_clarifier", "clarifying")])
        for attempt in range(2):
            res = await _analyze(run, text, sha, f"dir:analyze{attempt}")
            if "needs_input" not in res:
                kind, questions = res["kind"], dict(res["questions"])
                break
            qid = res["needs_input"]
            run.acc.question_ids.append(qid)
            if await _wait_question(run, qid, f"dir:note{attempt}") is None:
                raise _Blocked("question_unanswered", [qid])
            await run.step(
                f"dir:note{attempt}:sync",
                lambda a=attempt: s.direction.sync_clarifications(
                    locale=run.locale, idem_prefix=run.idem("dir", f"note{a}")
                ),
            )
        if kind is None:
            raise _Blocked("direction_unclear", run.acc.question_ids)
    if kind == "coarse":
        if not (d["scanned"] and d["selected"]):
            await _scope_gate(run, text, sha, d)
    else:
        for item in CHECKLIST_ITEMS:
            if not questions.get(item):
                continue
            qid = await _ensure_question(run, item, f"dir:clarify:{item}:ensure")
            if not qid:
                continue
            run.acc.question_ids.append(qid)
            if await _wait_question(run, qid, f"dir:clarify:{item}") is None:
                raise _Blocked("question_unanswered", [qid])
        if questions:
            await run.step(
                "dir:clarified",
                lambda: s.direction.sync_clarifications(locale=run.locale, idem_prefix=run.idem("dir")),
            )
    return {"kind": kind}


async def _scope_gate(run: _Run, text: str, sha: str, d: dict[str, Any]) -> list[str]:
    """Coarse direction: scan (unless the current text was scanned), then wait for the scope answer
    and record the chosen sub-directions. An answer naming no sub-direction selects nothing (blocking
    questions have no default): it is kept as a note and the question is asked again."""
    s = run.s
    if d["scanned"]:
        if not d["scope_question_id"]:
            raise _Blocked("no_subdirections")
        scope_qid = await _ensure_question(run, "scope", "dir:scope:ensure")
    else:
        scan = await _scan(run, text, sha, "dir:scan")
        scope_qid = scan["question_id"]
    if not scope_qid:
        raise _Blocked("no_subdirections")
    for attempt in range(MAX_SCOPE_ASKS):
        name = "dir:scope" if attempt == 0 else f"dir:scope{attempt}"
        run.acc.question_ids.append(scope_qid)
        answer = await _wait_question(run, scope_qid, name)
        if answer is None:
            raise _Blocked("scope_unanswered", [scope_qid])
        chosen = await run.step(
            f"{name}:apply",
            lambda q=scope_qid, a=answer, n=name: s.direction.apply_scope_answer(
                a.get("answer") or "",
                a.get("option_index"),
                question_id=q,
                locale=run.locale,
                idem=run.idem(n, "selected"),
            ),
        )
        if chosen:
            return list(chosen)
        if attempt + 1 < MAX_SCOPE_ASKS:
            scope_qid = await _ensure_question(
                run, "scope", f"{name}:reask", unclear_answer=answer.get("answer") or ""
            )
            if not scope_qid:
                raise _Blocked("no_subdirections")
    raise _Blocked("scope_unclear", [scope_qid])


# ============================================================================================
# verification (shared by explore and verify jobs)
# ============================================================================================


async def _complete_card_call(
    run: _Run, pid: str, snap: dict[str, Any], tag: str, papers: str | None = None
) -> dict[str, Any]:
    """The ``explorer.complete_card`` call of a user's point (steps ``<tag>:answers``, ``:direction``,
    ``:complete``). ``papers``: the references text (:func:`_point_references`); without it the papers as
    the user typed them (runs recorded before references were resolved)."""
    s = run.s
    answers = await run.step(f"{tag}:answers", _point_answers, s, pid)
    direction = await run.step(f"{tag}:direction", lambda: s.direction.read_text() or "none")
    settings = await run.step(f"{tag}:settings", _assumption_settings, s)
    user = snap.get("user_inputs") or {}
    return await run.llm(
        f"{tag}:complete",
        run.spec(
            f"{tag}:complete",
            "explorer",
            "explorer.complete_card",
            {
                "direction": direction,
                "idea": user.get("idea") or snap["problem"] or snap["title"],
                "card": card_text(snap),
                "papers": papers or ", ".join(user.get("papers") or []) or "none",
                "answers": answers,
                "settings": settings,
            },
            CompletedCard,
            "draft" if run.kind == "draft" else "complete_card",
            point_id=pid,
            allow_needs_input=True,
        ),
    )


async def _complete_card(run: _Run, pid: str, snap: dict[str, Any], tag: str, papers: str | None = None) -> str:
    """Verification-time card completion of a user's point without hypothesis or method (a card confirmed
    without them, or a point added without a draft): fills the empty fields or asks the user."""
    s = run.s
    res = await _complete_card_call(run, pid, snap, tag, papers)
    if res.get("error"):
        return "error"
    if res.get("needs_input"):
        q = await run.step(
            f"{tag}:ask",
            _ask_point_question,
            s,
            pid,
            res["needs_input"],
            run.job_id if run.has_job else None,
            run.idem(tag, "ask"),
        )
        run.acc.question_ids.append(q["question_id"])
        await run.findings(
            f"{tag}:ask:findings",
            run.round or None,
            [_finding("needs_input", point_id=pid, pid=pid, question=q["question_id"])],
        )
        return "needs_input"
    proposed = list(res["output"].get("assumptions") or [])
    if proposed:
        rec = await run.step(
            f"{tag}:assume",
            _record_card_assumptions,
            s,
            pid,
            proposed,
            paper_bases(snap),
            run.job_id if run.has_job else None,
            run.idem(tag, "assume"),
        )
        run.acc.question_ids.extend(q["question_id"] for q in rec["questions"])
        findings = [
            _finding("assumption", point_id=pid, pid=pid, assumption=aid) for aid in rec["assumptions"]
        ]
        findings += [
            _finding("needs_input", point_id=pid, pid=pid, question=q["question_id"])
            for q in rec["questions"]
            if q["blocking"]
        ]
        if findings:
            await run.findings(f"{tag}:assume:findings", run.round or None, findings)
        if rec["blocking"]:
            return "needs_input"  # a refused assumption became a blocking question: the card waits
    await run.step(f"{tag}:fill", _fill_card, s, pid, res["output"], run.idem(tag, "fill"))
    return "ok"


def _closest_ids(snap: dict[str, Any]) -> list[str]:
    """Keys of the works already found for the point (``doi:…``, ``arxiv:…``, ``openalex:…``)."""
    keys = (w.get("key") for w in snap.get("closest") or [] if isinstance(w, dict))
    return [k.strip() for k in keys if isinstance(k, str) and k.strip()]


def paper_bases(snap: dict[str, Any]) -> list[str]:
    """The only ``paper`` bases an assumption of the card completion may name: what the researcher listed
    (identifiers or titles as typed), the keys of the works Orange resolved them to (the papers block of
    :func:`_point_references`: ``doi:…``, ``arxiv:…``, ``pmid:…``) and the works already found for the
    point."""
    user = snap.get("user_inputs") or {}
    given = [p for p in user.get("papers") or [] if isinstance(p, str)]
    resolved = [
        str(r["work"]["key"])
        for r in user.get("references") or []
        if isinstance(r, dict) and isinstance(r.get("work"), dict) and r["work"].get("key")
    ]
    return list(dict.fromkeys([*given, *resolved, *_closest_ids(snap)]))


def point_budget_exhausted(exc: BaseException, pid: str) -> bool:
    """``exc`` is a :class:`BudgetExceeded` of the point scope of ``pid`` (``[budget] per_point_verify``
    or a raised point budget): only that point stops (plan §5.2 flag ``paused``, §5.6 "only the related
    part stops"); a job or project budget still pauses the whole job."""
    if not isinstance(exc, BudgetExceeded):
        return False
    details = exc.details or {}
    return details.get("scope") == "point" and details.get("id") == pid


def _pause_for_budget(s: ExploreServices, pid: str, idem: str) -> dict[str, Any]:
    """Flag a point ``paused`` (reason ``budget``) after its point budget ran out; it stays queued and is
    verified again once its budget is raised (``orange budget raise <amount> --point <id>``)."""
    if not s.points.exists(pid):
        return {"paused": False}
    p = s.points.set_flag(pid, "paused", True, "budget", actor=Actor.system("budget"), idem=idem)
    return {"paused": p.flags.paused, "status": p.status.value}


async def _stop_point_for_budget(run: _Run, pid: str, tag: str, exc: BudgetExceeded, title: str) -> str:
    """The point's own budget ran out: flag it paused, record a finding; returns ``paused_budget``."""
    await run.step(f"{tag}:budget_pause", _pause_for_budget, run.s, pid, run.idem(tag, "budget_pause"))
    details = exc.details or {}
    await run.findings(
        f"{tag}:budget:findings",
        run.round or None,
        [
            _finding(
                "point_budget",
                point_id=pid,
                pid=pid,
                title=title,
                spent=details.get("spent"),
                limit=details.get("limit"),
                currency=details.get("currency"),
            )
        ],
    )
    return "paused_budget"


def _defects_text(check: Mapping[str, Any]) -> str:  # i18n: allow — prompt input for the model
    """Give the reviser the open objections and both reasons without attribution."""
    blocks = []
    for state, heading in (
        ("fatal", "Fatal, confirmed by a second opinion"),
        ("undecided", "Possibly fatal, not settled"),
        ("todo", "To fix"),
    ):
        lines = []
        for d in check["defects"]:
            if d["state"] != state or d.get("done"):
                continue
            lines.append(f"- {fence(d['statement'])}")
            for key, label in (("proof", "Proof"), ("work_key", "Work"), ("quote", "Quote"), ("repair", "Repair")):
                if d.get(key):
                    lines.append(f"  {label}: {fence(d[key])}")
            if opinion := d.get("check"):
                lines.append(f"  Second opinion ({opinion['verdict']}): {fence(opinion.get('reasoning'))}")
                if opinion.get("repair"):
                    lines.append(f"  Repair: {fence(opinion['repair'])}")
        if lines:
            blocks.append("\n".join([heading, *lines]))
    return "\n\n".join(blocks) or "None."


def _reviews_text(reviews: Sequence[Mapping[str, Any]]) -> str:  # i18n: allow — prompt input for the model
    """The ``reviews`` prompt input of ``explorer.revise_card``: blinded (no model or family names)."""
    if not reviews:
        return "None."
    blocks = []
    for i, rev in enumerate(reviews, start=1):
        verdict = "PASSED" if rev.get("passed") else "FAILED"
        rationale = str(rev.get("rationale") or "").strip() or "(no argument recorded)"
        blocks.append(f"Reviewer {i} ({verdict}):\n{rationale}")
    return "\n\n".join(blocks)


def _norm_field(text: Any) -> str:
    return " ".join(str(text or "").split())


def _sanitize_revision_output(
    output: Mapping[str, Any], allowed: set[str], marker: str
) -> tuple[dict[str, Any], list[str]]:
    """Scrub work keys not in ``allowed`` from a ``RevisedCard`` payload."""
    discarded: list[str] = []
    clean = dict(output)
    for key in ("title", "problem", "hypothesis", "method", "claimed_delta", "validation_idea", "give_up_reason"):
        if key in clean and isinstance(clean[key], str):
            text, removed = scrub_keys(clean[key], allowed, marker)
            clean[key] = text
            discarded.extend(removed)
    clean_changes: list[dict[str, str]] = []
    for item in clean.get("changes") or []:
        if not isinstance(item, Mapping):
            continue
        obj, r1 = scrub_keys(str(item.get("objection") or ""), allowed, marker)
        resp, r2 = scrub_keys(str(item.get("response") or ""), allowed, marker)
        discarded.extend(r1)
        discarded.extend(r2)
        if obj.strip() and resp.strip():
            clean_changes.append({"objection": obj.strip(), "response": resp.strip()})
    clean["changes"] = clean_changes
    return clean, list(dict.fromkeys(discarded))


def _usable_revision(snap: Mapping[str, Any], out: Mapping[str, Any] | None) -> tuple[bool, str]:
    """Whether ``explorer.revise_card`` returned a substantive card revision (not ``give_up``, not
    empty, and changed in at least one of problem / hypothesis / method)."""
    if not out:
        return False, "error"
    if out.get("give_up"):
        return False, "give_up"
    core = ("problem", "hypothesis", "method")
    if any(not _norm_field(out.get(name)) for name in core):
        return False, "empty"
    if all(_norm_field(out.get(name)) == _norm_field(snap.get(name)) for name in core):
        return False, "unchanged"
    return True, "ok"


def _apply_revision(s: ExploreServices, pid: str, payload: dict[str, Any], idem: str) -> dict[str, Any]:
    """Store a revised card and its audit entry via ``PointService.update_fields`` (idempotent on
    ``idem``) and return the refreshed point snapshot including its updated ``evidence_stamp``."""
    from orange_core.clock import utcnow

    with s.workspace.transaction():
        if s.workspace.events.get_by_idem(idem) is None:
            p = s.points.get(pid)
            snapshot = payload["snapshot"]
            if any(snapshot.get(k) != v for k, v in _point_card(p).items()) or _user_edited(
                s, pid, since=payload["check_edits_since"]
            ):
                return {"skipped": "card_changed"}
            out = payload["output"]
            patch: dict[str, Any] = {}
            previous: dict[str, Any] = {}
            new_title = single_line(str(out.get("title") or ""))
            if new_title and new_title != p.title:
                previous["title"] = p.title
                patch["title"] = new_title
            for name in ("problem", "hypothesis", "method"):
                new_val = str(out.get(name) or "").strip()
                if new_val and new_val != getattr(p, name).strip():
                    previous[name] = getattr(p, name)
                    patch[name] = new_val
            new_delta = str(out.get("claimed_delta") or "").strip()
            if new_delta and new_delta != p.claimed_delta.strip():
                previous["claimed_delta"] = p.claimed_delta
                patch["claimed_delta"] = new_delta
            new_datasets = [str(d).strip() for d in out.get("datasets") or [] if str(d).strip()]
            if new_datasets and new_datasets != list(p.resources.datasets):
                previous["datasets"] = list(p.resources.datasets)
                patch["resources"] = {**p.resources.model_dump(mode="json"), "datasets": new_datasets}
            new_val_idea = str(out.get("validation_idea") or "").strip()
            if new_val_idea and new_val_idea != p.validation.mve_plan.strip():
                previous["validation_idea"] = p.validation.mve_plan
                patch["validation"] = {**p.validation.model_dump(mode="json"), "mve_plan": new_val_idea}
            prov = p.provenance.model_dump(mode="json")
            new_queries = [str(q).strip() for q in out.get("search_queries") or [] if str(q).strip()]
            if new_queries and new_queries != list(p.provenance.search_queries):
                previous["search_queries"] = list(p.provenance.search_queries)
                prov["search_queries"] = new_queries
            if payload.get("model"):
                prov["models"] = list(dict.fromkeys([*prov["models"], str(payload["model"])]))
            if payload.get("prompt_ref"):
                prov["prompts"] = list(dict.fromkeys([*prov["prompts"], str(payload["prompt_ref"])]))
            if payload.get("trace_id"):
                prov["traces"] = list(dict.fromkeys([*prov["traces"], str(payload["trace_id"])]))
            patch["provenance"] = prov
            rev_entry = PointRevision(
                previous=previous,
                check=payload.get("check"),
                reviews=[ReasoningReview.model_validate(r) for r in payload.get("reviews") or []],
                changes=[RevisionChange.model_validate(c) for c in out.get("changes") or []],
                model=str(payload.get("model") or ""),
                ts=utcnow(),
            )
            patch["revisions"] = [
                *[r.model_dump(mode="json") for r in p.revisions],
                rev_entry.model_dump(mode="json"),
            ]
            s.points.update_fields(pid, patch, actor=Actor.agent("explorer"), idem=idem)
        p_after = s.points.get(pid)
        refreshed = _load_point(s, pid)
        assert refreshed is not None
        refreshed["experiment_evidence"] = _evidence_snapshot(p_after)
        refreshed["evidence_stamp"] = _evidence_stamp(p_after)
        return refreshed


async def _verify_point(
    run: _Run, pid: str, tag: str, *, start_with_revise: bool = False
) -> str:
    """Quick verification of one queued point (EXPLORE-PIPELINE §3); returns the outcome.

    The point's own budget running out (:func:`point_budget_exhausted`) stops only this point: it goes
    back to the queue flagged ``paused`` (reason ``budget``), the outcome is ``paused_budget`` and the
    job continues with the next point. A job or project budget pauses the job as before."""
    s = run.s
    st = run.acc.settings
    snap = await run.step(f"{tag}:load", _load_point, s, pid)
    if snap is None:
        return "not_found"
    if (
        snap["status"] not in ("queued", "verifying")
        or snap["needs_input"]
        or snap["paused"]
        or snap["failed"]
    ):
        return "skipped"
    needs_completion = not snap["hypothesis"].strip() or not snap["method"].strip()
    papers = None
    resolved_now = bool(snap.get("unresolved_refs"))
    given = snap.get("user_inputs") or {}
    has_refs = bool(given.get("references") or given.get("pdfs"))
    # (``unresolved_refs`` is absent from snapshots of runs recorded before references were resolved)
    if resolved_now or ("unresolved_refs" in snap and needs_completion and has_refs):
        name = f"{tag}:refs"
        refs = await run.step(name, _point_references, s, pid, _literature_usage(run, name, "verify", pid))
        papers = str(refs.get("papers") or "none")
        if resolved_now:
            snap = await run.step(f"{tag}:reload", _load_point, s, pid)
    if needs_completion:
        try:
            completed = await _complete_card(run, pid, snap, tag, papers)
        except BudgetExceeded as exc:
            if not point_budget_exhausted(exc, pid):
                raise
            return await _stop_point_for_budget(run, pid, tag, exc, snap["title"])
        if completed != "ok":
            return completed
        snap = await run.step(f"{tag}:filled" if resolved_now else f"{tag}:reload", _load_point, s, pid)
    began = await run.step(f"{tag}:begin", _begin_verification, s, pid, run.job_id, run.idem(tag, "begin"))
    if began.get("error"):
        return "skipped"
    if "evidence" in began:  # absent in steps recorded before the snapshot moved here
        snap = {**snap, "experiment_evidence": began["evidence"], "evidence_stamp": began["evidence_stamp"]}
    try:
        return await _verify_body(run, pid, snap, st, tag, start_with_revise=start_with_revise)
    except Exception as exc:
        # never leave the point ``verifying``: it goes back to the queue (budget: retried after the
        # resume; cancel / pause: not counted as a failure; any other error counts towards
        # MAX_VERIFY_FAILURES), then the error propagates - except when the point's own budget ran
        # out: then only this point stops
        if isinstance(exc, BudgetExceeded):
            reason = "budget"
        elif isinstance(exc, JobCancelled):
            reason = "verify_cancelled"
        elif isinstance(exc, JobPaused):
            reason = "verify_paused"
        else:
            reason = "verification_error"
        await run.step(f"{tag}:abort", _abort_verification, s, pid, reason, run.idem(tag, "abort"))
        if point_budget_exhausted(exc, pid):
            assert isinstance(exc, BudgetExceeded)
            return await _stop_point_for_budget(run, pid, tag, exc, snap["title"])
        raise


async def _verify_pass(
    run: _Run,
    pid: str,
    snap: dict[str, Any],
    st: dict[str, Any],
    pass_tag: str,
    *,
    force_rescore: bool = False,
    previous_works: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """One literature + novelty + score + reasoning pass of verification (step prefix ``pass_tag``).

    With ``force_rescore=True`` (after a card revision) existing scores are ignored and a fresh judge
    panel scores the revised card; the reasoning reviewers never see earlier reviews or any mention of
    a revision."""
    s = run.s
    depth = st["depth"]
    retrieval = st.get("retrieval_language")
    expanded: list[str] = []
    # expansion runs when no existing query is in the retrieval language: a point without queries
    # (added by the user), or one whose queries are all Chinese while the sources are searched in
    # English. Runs recorded before the retrieval language existed keep the old condition.
    existing = list(snap["queries"])
    needs_terms = not existing or (
        retrieval is not None and not any(_query_in_language(q, retrieval) for q in existing)
    )
    if st.get("query_expansion") and needs_terms:
        # the literature scout proposes queries in the field's vocabulary, written in the retrieval
        # language; only those keywords leave the machine (plan §5.8). Optional: a routing change
        # since the settings step only skips it (a budget stop still stops the job).
        try:
            terms = await run.llm(
                f"{pass_tag}:terms",
                run.spec(
                    f"{pass_tag}:terms",
                    "literature_scout",
                    "literature_scout.search_terms",
                    {"card": card_text(snap)},
                    SearchTerms,
                    "verify",
                    point_id=pid,
                    language=retrieval,
                ),
            )
        except (BudgetExceeded, PriceUnknown):
            raise
        except OrangeError as exc:
            terms = {"error": {"code": exc.code, "message": str(exc)}}
        expanded = expansion_queries(terms.get("output"), language=retrieval)
        if expanded:
            snap = {**snap, "queries": list(dict.fromkeys([*existing, *expanded]))}
        elif terms.get("error"):
            log.info("search-term expansion of %s failed: %s", pid, terms["error"].get("code"))
    queries = verify_queries(snap, language=retrieval)
    lit = await run.step(
        f"{pass_tag}:lit",
        _card_literature,
        s,
        queries,
        VERIFY_WORKS,
        _lookup_card(snap),
        usage=_literature_usage(run, f"{pass_tag}:lit", "verify", pid),
        references=snap.get("references", ()),
        reference_works=[
            *_reference_works(snap),
            *snap.get("closest", ()),
            *(w for w in previous_works if w["key"] in snap.get("cited", ())),
        ],
        cited=snap.get("cited", ()),
    )
    works = lit["works"]
    allowed = {w["key"] for w in works}
    by_key = {w["key"]: w for w in works}
    await run.stop_verify_if_cancelled(f"{pass_tag}:screen:cancel")
    critic = await run.step(f"{pass_tag}:critic", _pick_critic, s, _families(s, snap["models"]))
    card = card_text(snap)
    screen_res = await run.llm(
        f"{pass_tag}:screen",
        run.spec(
            f"{pass_tag}:screen",
            "novelty_critic",
            "novelty_critic.screen",
            {"card": card, "works": works_text(works), "n_anchors": n_anchors()},
            NoveltyScreen,
            "verify",
            point_id=pid,
            model_override=critic,
        ),
    )
    panel = st["panel"]
    findings: list[dict[str, Any]] = []
    if screen_res.get("error"):
        await run.step(
            f"{pass_tag}:abort",
            _abort_verification,
            s,
            pid,
            "verification_error",
            run.idem(pass_tag, "abort"),
        )
        return {"error": True}
    await run.stop_verify_if_cancelled(f"{pass_tag}:reason:cancel")
    marker = t("explore.scrubbed_reference", run.locale)
    screen, discarded = sanitize_screen(screen_res["output"], allowed, marker)
    if discarded:
        findings.append(
            _finding("hallucinated_keys", point_id=pid, count=len(discarded), title=snap["title"])
        )
    n_cap = 0 if screen["refuted_by"] else int(screen["n_score"])
    novelty_text = (
        f"n_score={screen['n_score']}; refuted_by={screen['refuted_by'] or 'none'}; {screen['rationale']}"
    )

    # scores: existing pre-verification scores (N capped by the re-check) or a fresh panel
    score_update: dict[str, Any] = {}
    scores_now: dict[str, float] = {k: float(v["value"]) for k, v in snap["scores"].items()}
    if snap["has_pre_scores"] and not force_rescore:
        capped = _capped_n(snap["scores"]["N"], n_cap)
        if capped is not None:
            score_update["N"] = capped
            scores_now["N"] = capped["value"]
    else:
        judge_specs = []
        for j, member in enumerate(panel):
            name = f"{pass_tag}:judge:{j}"
            judge_specs.append(
                run.llm(
                    name,
                    run.spec(
                        name,
                        "judge",
                        f"judge.score_v{j % 3 + 1}",
                        {
                            "card": card,
                            "novelty": novelty_text,
                            "works": works_text(works),
                            "constraints": st["constraints"],
                        },
                        JudgeScores,
                        "score",
                        point_id=pid,
                        model_override=member["model"],
                    ),
                )
            )
        judged = await _gather(judge_specs)
        judgements = [
            {**r, "family": r.get("family") or member["family"], "model": r.get("model") or member["model"]}
            for r, member in zip(judged, panel, strict=True)
        ]
        scrubbed: list[str] = []
        built = _build_scores(judgements, n_cap=n_cap, allowed=allowed, marker=marker, scrubbed=scrubbed)
        if built is None:
            await run.step(
                f"{pass_tag}:abort",
                _abort_verification,
                s,
                pid,
                "verification_error",
                run.idem(pass_tag, "abort"),
            )
            return {"error": True}
        if scrubbed:
            findings.append(
                _finding("hallucinated_keys", point_id=pid, count=len(scrubbed), title=snap["title"])
            )
        score_update = built
        scores_now = {k: v["value"] for k, v in built.items()}

    # recorded experiment evidence decides E (design §6); ``snap.get`` keeps the step sequence of
    # runs recorded before the key existed
    ev_snap = snap.get("experiment_evidence")
    if ev_snap is not None:
        scores_now["E"] = float(ev_snap["e_score"])
    else:
        scores_now.pop("E", None)
    passes = bool(ev_snap is not None and ev_snap["passes"])
    compared = ev_snap if ev_snap is not None and ev_snap.get("compared", True) else None

    # reasoning verification by >= 2 model families (3 for deep); passing evidence replaces it
    verifiers: list[dict[str, Any]] = []
    if not passes:
        for member in panel:
            if member["family"] and member["family"] not in {v["family"] for v in verifiers}:
                verifiers.append(member)
        verifiers = verifiers[: 3 if depth == "deep" else 2]
    await run.progress(
        pass_tag, "verifying", agents=[run.agent("judge", "reasoning", point_id=pid, models=len(verifiers))]
    )
    reviews: list[dict[str, Any]] = []
    upgrade = ""
    check = None
    if not passes and st.get("review_rule") == review_rule.RULE:
        async def ask(call: ReviewCall) -> dict[str, Any]:
            name = f"{pass_tag}:{call.step}"
            return await run.llm(
                name,
                run.spec(
                    name, "judge", call.prompt_id, call.vars, call.output_type, "verify",
                    point_id=pid, model_override=call.model, avoid_families=call.avoid_families,
                ),
            )

        result = await review_by_reasoning(
            ask,
            ReviewInputs(
                card=card, works=works, works_text=works_text(works),
                scores=", ".join(f"{d}={scores_now[d]:.1f}" for d in _DIMS if d in scores_now) or "none",
                novelty=novelty_text, limits=st["constraints"],
            ),
            verifiers=verifiers, panel=panel, author_families=_families(s, snap["models"]),
            scrub=lambda text: scrub_keys(text, allowed, marker),
            gather=_gather,
            before_checks=lambda: run.stop_verify_if_cancelled(f"{pass_tag}:check:cancel"),
        )
        if result is not None:
            reviews, upgrade = result.reviews, result.upgrade
            check = {**result.check, "card_digest": snap["card_digest"]}
            for count in result.invented:
                if count:
                    findings.append(_finding("hallucinated_keys", point_id=pid, count=count, title=snap["title"]))
    elif not passes:
        reason_calls = []
        for k, member in enumerate(verifiers):
            name = f"{pass_tag}:reason:{k}"
            reason_calls.append(
                run.llm(
                    name,
                    run.spec(
                        name,
                        "judge",
                        "judge.reasoning_verify",
                        {
                            "card": card,
                            "works": works_text(works),
                            "scores": ", ".join(f"{d}={scores_now[d]:.1f}" for d in _DIMS if d in scores_now)
                            or "none",
                            "novelty": novelty_text,
                            "mve_limits": st["constraints"],
                        },
                        ReasoningVerdict,
                        "verify",
                        point_id=pid,
                        model_override=member["model"],
                    ),
                )
            )
        reasoned = await _gather(reason_calls)
        upgrades: list[tuple[int, str]] = []
        for r, member in zip(reasoned, verifiers, strict=True):
            if r.get("error") or not r.get("output"):
                continue
            out = r["output"]
            chain = out.get("literature_chain") or []
            argument, scrubbed_keys = scrub_keys(str(out.get("argument") or ""), allowed, marker)
            linked = {str(link.get("key")) for link in chain}
            invented = {k for k in linked if match_key(k, allowed) is None} | set(scrubbed_keys)
            if invented:
                findings.append(
                    _finding("hallucinated_keys", point_id=pid, count=len(invented), title=snap["title"])
                )
            reviews.append(
                {
                    "model": r.get("model") or member["model"],
                    "family": r.get("family") or member["family"],
                    "passed": bool(out["passes"]),
                    "rationale": argument[:2000],
                }
            )
            upgrade_text = scrub_keys(str(out.get("upgrade_experiment") or ""), allowed, marker)[0].strip()
            if upgrade_text:
                upgrades.append((0 if out["passes"] else 1, upgrade_text))
        upgrade = min(upgrades, key=lambda u: u[0])[1] if upgrades else ""

    if not passes and len({r["family"] for r in reviews}) < 2:
        await run.step(
            f"{pass_tag}:abort",
            _abort_verification,
            s,
            pid,
            "verification_error",
            run.idem(pass_tag, "abort"),
        )
        return {"error": True}

    return {
        "error": False,
        "works": works,
        "by_key": by_key,
        "screen": screen,
        "score_update": score_update,
        "scores_now": scores_now,
        "ev_snap": ev_snap,
        "passes": passes,
        "compared": compared,
        "check": check,
        "reviews": reviews,
        "upgrade": upgrade,
        "expanded": expanded,
        "findings": findings,
    }


async def _optional_verification_call(s: ExploreServices, spec: LlmSpec) -> dict[str, Any]:
    # Record preparation errors as failed calls. Replaying an older raised error still aborts as before.
    try:
        return await _llm_step(s, spec)
    except (BudgetExceeded, JobPaused, JobCancelled):
        raise
    except PriceUnknown as exc:
        # A route changed after preflight. Pause the active job before an unpriced call.
        raise BudgetExceeded(exc.message, details=exc.details) from exc
    except OrangeError as exc:
        return {"error": {"code": exc.code, "message": str(exc)}}


async def _revise_step(
    run: _Run,
    pid: str,
    snap: dict[str, Any],
    st: dict[str, Any],
    tag: str,
    *,
    check: Mapping[str, Any] | None,
    reviews: Sequence[Mapping[str, Any]],
    upgrade: str,
    works: Sequence[dict[str, Any]],
    on_demand: bool = False,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Propose and conditionally apply one revision, returning the revised snapshot and findings."""
    await run.progress(
        f"{tag}:revise",
        "verifying",
        agents=[run.agent("explorer", "revising_point", point_id=pid)],
    )
    res = await run.step(
        f"{tag}:revise",
        _optional_verification_call,
        run.s,
        run.spec(
            f"{tag}:revise",
            "explorer",
            "explorer.revise_card",
            {
                "card": card_text(snap),
                "reviews": _defects_text(check) if check is not None else _reviews_text(reviews),
                "upgrade_experiment": upgrade.strip() or "none",
                "works": works_text(works),
                "limits": st["constraints"],
            },
            RevisedCard,
            "verify",
            point_id=pid,
        ),
    )
    findings: list[dict[str, Any]] = []
    if res.get("error") or not res.get("output"):
        findings.append(_finding("revision_failed", point_id=pid, pid=pid, title=snap["title"], reason="error"))
        return None, findings
    allowed = {w["key"] for w in works}
    marker = t("explore.scrubbed_reference", run.locale)
    clean, discarded = _sanitize_revision_output(res["output"], allowed, marker)
    if discarded:
        findings.append(_finding("hallucinated_keys", point_id=pid, count=len(discarded), title=snap["title"]))
    usable, status = _usable_revision(snap, clean)
    if not usable:
        if status == "give_up":
            reason = " ".join(str(clean.get("give_up_reason") or "").split()) or "-"
            findings.append(
                _finding("revision_given_up", point_id=pid, pid=pid, title=snap["title"], reason=reason)
            )
        else:
            findings.append(
                _finding("revision_failed", point_id=pid, pid=pid, title=snap["title"], reason=status)
            )
        return None, findings
    revised = await run.step(
        f"{tag}:revise:apply",
        _apply_revision,
        run.s,
        pid,
        {
            "snapshot": snap,
            "check_edits_since": snap.get("snapshot_seq", 0) if on_demand else 0,
            "output": clean,
            "check": check,
            "reviews": list(reviews),
            "model": res.get("model") or "",
            "prompt_ref": res.get("prompt_ref") or "",
            "trace_id": res.get("trace_id") or "",
        },
        run.idem(tag, "revise", "apply"),
    )
    if reason := revised.get("skipped"):
        findings.append(_finding("revision_failed", point_id=pid, pid=pid, title=snap["title"], reason=reason))
        return None, findings
    findings.append(_finding("point_revised", point_id=pid, pid=pid, title=revised["title"]))
    return revised, findings


def _keep_verdict(s: ExploreServices, pid: str, idem: str) -> dict[str, Any]:
    """An unsuccessful --revise restores the last decision with its original reasons, and what had made
    it stale before the point was queued."""
    with s.workspace.transaction():
        p = s.points.get(pid)
        last = next(h for h in reversed(p.history) if h.action == Action.FINISH_VERIFY.value)
        if p.status is PointStatus.VERIFYING:
            queued = next(h for h in reversed(p.history) if h.to is PointStatus.QUEUED and h.from_ in REVERIFIABLE)
            stale, reasons = _stale_before(s.workspace.events.effective_events(0), p, queued.seq or 0)
            for reason in reasons or [None] * stale:
                s.points.set_flag(pid, PointFlag.STALE, True, reason, actor=Actor.system("verify"))
            s.points.finish_verification(pid, last.to, reason=last.reason, archive_below_bar=False, idem=idem)
        return {"outcome": last.to.value, "reason": last.reason, "outdated": check_outdated(p)}


def _verification_finding(
    outcome: PointStatus,
    pid: str,
    title: str,
    reasons: list[str],
    check: ReasoningCheck | None,
    finished: Mapping[str, Any],
) -> list[dict[str, Any]]:
    if outcome is PointStatus.VERIFIED and finished.get("outdated"):
        return []  # said of a text the card no longer has: not a result for the point
    if outcome is PointStatus.VERIFIED and check is not None:
        return [_finding("no_fatal_flaw", point_id=pid, pid=pid, title=title, fixes=len(open_fixes(check)))]
    return [_finding(outcome.value, point_id=pid, pid=pid, title=title, reasons=", ".join(reasons))]


def _objection_judged(check: Mapping[str, Any] | None) -> bool:
    """Whether an open claim is more than a second opinion that failed for technical reasons: a card is
    not rewritten because of an outage. Without a check (earlier rule) the reviewers judged themselves."""
    return check is None or any(
        d["state"] != "todo" and (d.get("check") or {}).get("verdict") != "failed" for d in check["defects"]
    )


async def _verify_body(
    run: _Run,
    pid: str,
    snap: dict[str, Any],
    st: dict[str, Any],
    tag: str,
    *,
    start_with_revise: bool = False,
) -> str:
    s = run.s
    job = run.job_id if run.has_job else None
    depth = st["depth"]
    panel = st["panel"]
    already_revised = bool(snap.get("revision_pending"))
    findings: list[dict[str, Any]] = []

    if start_with_revise and not already_revised:
        # On-demand --revise: skip the first pass and revise directly from the stored reasoning reviews.
        stored_reviews = list(snap.get("reasoning_reviews") or [])
        stored_upgrade = str(snap.get("upgrade_experiment") or "")
        stored_works = [_kept_work_summary(w) for w in snap.get("closest") or [] if isinstance(w, Mapping) and w.get("key")]
        revised, rev_findings = await _revise_step(
            run, pid, snap, st, tag,
            check=snap.get("reasoning_check"),
            reviews=stored_reviews, upgrade=stored_upgrade, works=stored_works, on_demand=True,
        )
        findings.extend(rev_findings)
        await run.stop_verify_if_cancelled(f"{tag}:revise:cancel")
        if revised is None:
            finished = await run.step(f"{tag}:finish", _keep_verdict, s, pid, run.idem(tag, "finish"))
            outcome = PointStatus(finished["outcome"])
            reasons = (finished.get("reason") or "").split(",")
            previous = snap.get("reasoning_check")
            check = ReasoningCheck.model_validate(previous) if previous else None
            findings += _verification_finding(outcome, pid, snap["title"], reasons, check, finished)
            await run.findings(f"{tag}:findings", run.round or None, findings)
            return outcome.value
        snap = revised
        active = await _verify_pass(run, pid, snap, st, f"{tag}:rev1", force_rescore=True)
        if active.get("error"):
            return "error"
        findings.extend(active["findings"])
    else:
        pass1 = await _verify_pass(run, pid, snap, st, tag, force_rescore=already_revised)
        if pass1.get("error"):
            return "error"
        findings.extend(pass1["findings"])
        active = pass1
        eligible = (
            not already_revised
            and bool(st.get("revise_after_review"))
            and depth in ("standard", "deep")
            and snap.get("origin") == Origin.AGENT.value
            and not snap.get("user_edited")
            and not pass1["passes"]
            and pass1["ev_snap"] is None
            and any(not r["passed"] for r in pass1["reviews"])
            and _objection_judged(pass1["check"])
            and passes_pre_gates(
                {Dimension(k): v for k, v in pass1["scores_now"].items()},
                refuted=pass1["screen"]["refuted_by"] is not None,
                ethics_blocked=bool(snap.get("ethics_block")),
            )
        )
        if eligible:
            revised, rev_findings = await _revise_step(
                run,
                pid,
                snap,
                st,
                tag,
                check=pass1["check"],
                reviews=pass1["reviews"],
                upgrade=pass1["upgrade"],
                works=pass1["works"],
            )
            findings.extend(rev_findings)
            await run.stop_verify_if_cancelled(f"{tag}:revise:cancel")
            if revised is not None:
                snap = revised
                pass2 = await _verify_pass(
                    run, pid, snap, st, f"{tag}:rev1", force_rescore=True, previous_works=pass1["works"]
                )
                if pass2.get("error"):
                    return "error"
                findings.extend(pass2["findings"])
                active = pass2

    by_key = active["by_key"]
    screen = active["screen"]
    score_update = active["score_update"]
    scores_now = active["scores_now"]
    passes = active["passes"]
    compared = active["compared"]
    reviews = active["reviews"]
    upgrade = active["upgrade"]
    expanded = active["expanded"]

    refuted_ref = _work_ref(by_key[screen["refuted_by"]]) if screen["refuted_by"] else None
    check = ReasoningCheck.model_validate(active["check"]) if active["check"] else None
    review_models = [ReasoningReview.model_validate(r) for r in reviews]
    dims = {Dimension(k): v for k, v in scores_now.items()}
    ethics = bool(snap.get("ethics_block"))
    evidence_kind = EvidenceType.EXPERIMENT if passes else EvidenceType.REASONING
    evidence_rigor = {item: True for item in RigorItem} if passes else None
    provisional = classify_verification(
        dims,
        evidence_type=evidence_kind,
        meets_save_rule=True,
        reasoning_check=check,
        reasoning_reviews=review_models,
        rigor=evidence_rigor,
        refuted=refuted_ref is not None,
        ethics_blocked=ethics,
    )
    verdicts: list[dict[str, Any]] = []
    meets = True
    venue_failed = False
    # the save rule's targets: the configured ones only (an empty list keeps every good point)
    targets = st["targets"]
    user_target: str | None = None
    user_first: str | None = None  # a configured target the user named: assessed first
    # the venue the user gave with the point, as the ``:load`` step resolved it (``None``: none given, or
    # no profile of it)
    user_venue = snap.get("venue")
    if provisional.outcome is PointStatus.VERIFIED and st.get("assess_user_venue") and user_venue:
        # the venue the user named for this point (``orange point add --venue``) is assessed first and its
        # verdict recorded, but it does not decide whether the point is kept (the save rule) — unless it
        # is one of the configured targets, which keeps its say in the save rule
        uv = await run.step(
            f"{tag}:user_venue",
            _user_venue_target,
            s,
            str(user_venue),
            targets,
            bool(st.get("user_venue_first")),
        )
        user_target = uv.get("target") or None
        user_first = uv.get("configured") or None
    if provisional.outcome is PointStatus.VERIFIED and (targets or user_target):
        ordered = ([{"id": user_target, "priority": None}] if user_target else []) + _targets_by_priority(
            targets
        )
        if user_first is not None:
            ordered.sort(key=lambda t: 0 if t["id"] == user_first else 1)  # stable: the rest by priority
        await run.progress(
            tag,
            "assessing",
            agents=[run.agent("venue_assessor", "assessing", point_id=pid, targets=len(ordered))],
        )
        point_like = {
            "id": pid,
            "title": snap["title"],
            "problem": snap["problem"],
            "hypothesis": snap["hypothesis"],
            "method": snap["method"],
            "claimed_increment": snap["claimed_delta"],
            "scores": scores_now,
            "closest_work": [_work_ref(by_key[c["key"]], c["differences"]) for c in screen["closest"]]
            or snap["closest"],
            # the same rule as ``assessment_evidence``: only a comparison counts as an experiment
            "evidence_type": "experiment" if compared is not None else "reasoning",
            "seeds": compared["seeds"] if compared is not None else None,
            "rigor_passed": compared["rigor_passed"] if compared is not None else None,
        }
        extra = [m["model"] for m in panel] if depth == "deep" else []
        from orange_core.shared_types import VenueVerdict
        from orange_core.venues.save_rule import save_decision

        def target_verdicts() -> list[VenueVerdict]:
            """The configured targets' verdicts (the user's own venue never counts for the save rule)."""
            return [
                VenueVerdict.model_validate(v)
                for v in verdicts
                if user_target is None or str(v.get("target_id") or "") != user_target
            ]

        for k, target in enumerate(ordered):
            if (
                depth != "deep"
                and targets
                and target["id"] != user_target
                and (counted := target_verdicts())
                and save_decision(counted, targets, st["save_threshold"]).saved
            ):
                break  # quick / standard: the save rule is met on one target already (plan §5.4)
            await run.stop_verify_if_cancelled(f"{tag}:venue:{k}:cancel")
            name = f"{tag}:venue:{k}"
            res = await run.step(
                name,
                _assess_venue,
                s,
                {
                    "target": target["id"],
                    "point": point_like,
                    "locale": run.locale,
                    "job_id": job,
                    "point_id": pid,
                    "idem": run.idem(name),
                    "extra_models": extra,
                    "systems": list(st.get("systems") or []),  # absent in runs recorded before D9
                },
            )
            if res.get("verdict"):
                verdicts.append(res["verdict"])
            else:
                findings.append(
                    _finding("venue_failed", point_id=pid, target=target["id"], error=res.get("error"))
                )
        if targets:
            counted = target_verdicts()
            if counted:
                meets = save_decision(counted, targets, st["save_threshold"]).saved
            else:
                venue_failed = True  # no configured target could be assessed
        # without configured targets the user's venue is recorded only: ``meets`` stays True
    final = classify_verification(
        dims,
        evidence_type=evidence_kind,
        meets_save_rule=meets,
        reasoning_check=check,
        reasoning_reviews=review_models,
        rigor=evidence_rigor,
        refuted=refuted_ref is not None,
        ethics_blocked=ethics,
    )
    outcome = final.outcome
    reasons = list(final.reasons)
    if outcome is PointStatus.VERIFIED and venue_failed:
        outcome, reasons = PointStatus.INCONCLUSIVE, ["venue_assessment_failed"]
    if not passes and outcome is PointStatus.VERIFIED and not upgrade.strip():
        outcome, reasons = PointStatus.INCONCLUSIVE, ["upgrade_experiment_missing"]
    if not passes and depth != "quick":
        reasons.append("mve_fallback_reasoning")
    finished = await run.step(
        f"{tag}:finish",
        _finish_point,
        s,
        pid,
        {
            "outcome": outcome.value,
            "scores": score_update,
            "check": active["check"],
            "reviews": reviews,
            "refuted_by": refuted_ref,
            "verdicts": verdicts,
            "upgrade": upgrade,
            "reason": ",".join(reasons),
            "search_queries": expanded,
            "closest_work": (
                [_work_ref(by_key[c["key"]], c["differences"]) for c in screen["closest"]]
                if active["works"] else None
            ),
            "idem": run.idem(tag, "finish"),
            "evidence_type": evidence_kind.value,
            "evidence_stamp": snap.get("evidence_stamp"),
        },
    )
    if finished.get("outcome") != outcome.value:
        # Older finish steps returned only the changed outcome.
        outcome = PointStatus(finished["outcome"])
        reasons = ["evidence_run_void"]
    if finished.get("reason"):
        reasons = finished["reason"].split(",")
    if refuted_ref:
        findings.append(
            _finding(
                "refuted",
                point_id=pid,
                title=snap["title"],
                key=refuted_ref["key"],
                work=refuted_ref["title"],
            )
        )
    findings += _verification_finding(outcome, pid, snap["title"], reasons, check, finished)
    await run.findings(f"{tag}:findings", run.round or None, findings)
    return outcome.value


_PRIORITY_RANK = {"primary": 0, "secondary": 1, "fallback": 2}


def _targets_by_priority(targets: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Targets in assessment order: primary, secondary, fallback, then targets without a priority;
    config order within one priority (the save rule's primary target comes first)."""
    return sorted(targets, key=lambda target: _PRIORITY_RANK.get(str(target.get("priority") or ""), 3))


# ============================================================================================
# explore rounds
# ============================================================================================


async def _explore_generate(
    run: _Run, rnd: int, panel: list[dict[str, Any]], findings: list[dict[str, Any]]
) -> int:
    """Layer 1 of one round (EXPLORE-PIPELINE §2 steps 2-7): context, explorers, dedupe, novelty
    screen, judge panel and candidate creation. Appends round findings to ``findings`` and returns
    the number of new live candidates created."""
    s = run.s
    st = run.acc.settings
    acc = run.acc
    tag = f"r{rnd}"

    await run.progress(tag, "context")
    context = await run.step(
        f"{tag}:context",
        _round_context_and_knowledge,
        s,
        {
            "job_id": run.job_id if run.has_job else None,
            "stage": "explore",
            "idem": run.idem(f"{tag}:context"),
        },
        {"job_id": run.job_id, "rnd": rnd, "idem": run.idem(f"{tag}:context")} if st.get("my_reasons") else None,
    )
    knowledge = str(context.get("knowledge") or "none")
    known = context["known"][-KNOWN_POINTS_IN_CONTEXT:]
    common = {
        "direction": context["direction"],
        "clarifications": context["clarifications"],
        "subdirections": "\n".join(
            f"- {sd['id']}: {sd['title']} — {sd['summary']}" for sd in context["subdirections"]
        )
        or "none",
        "known_points": _known_lines(known),
        "negative_memory": _negative_lines(context["negative"]),
        "researcher_notes": (context.get("notes") or {}).get("text") or "none",
        "findings": "\n".join(f"- {plain_line(f)}" for f in context["findings"]) or "none",
        "knowledge": knowledge,
        "max_cards": str(st["cards_per_explorer"]),
        "round": str(rnd),
    }

    # --- layer 1: explorers in parallel
    perspectives = list(st["explorers"])
    await run.progress(
        tag,
        "exploring",
        agents=[run.agent(f"explorer.{p}", "exploring", perspective=p) for p in perspectives],
    )
    explored = await _gather(
        [
            run.llm(
                f"{tag}:explore:{p}",
                run.spec(
                    f"{tag}:explore:{p}", f"explorer.{p}", f"explorer.{p}", common, ExplorerCards, "explore"
                ),
            )
            for p in perspectives
        ]
    )
    cards: list[dict[str, Any]] = []
    for p, res in zip(perspectives, explored, strict=True):
        if res.get("error"):
            findings.append(_finding("explorer_failed", perspective=p, error=res["error"]["code"]))
            continue
        for card in res["output"]["cards"][: st["cards_per_explorer"]]:
            cards.append(
                {
                    "perspective": p,
                    "card": card,
                    "model": res["model"],
                    "prompt_ref": res["prompt_ref"],
                    "trace_id": res["trace_id"],
                }
            )

    # --- dedupe (pure)
    await run.progress(tag, "deduplicating")
    kept, dups = dedupe_cards(cards, [*context["known"], *context["negative"]])
    for d in dups:
        title = d["card"]["title"]
        acc.dropped.append(
            {
                "title": title,
                "reason": "duplicate",
                "reason_text": t("explore.drop.duplicate", run.locale, of=d["duplicate_of"]),
            }
        )
        findings.append(_finding("duplicate", title=title, duplicate_of=d["duplicate_of"]))
    acc.dropped_count += len(dups)

    # --- cheap novelty screen
    await run.stop_if_cancelled(f"{tag}:screen:control")
    await run.progress(
        tag, "screening", agents=[run.agent("novelty_critic", "screening", cards=len(kept))] if kept else []
    )
    lits = await _gather(
        [
            run.step(
                f"{tag}:lit:{i}",
                _card_literature,
                s,
                list(entry["card"]["search_queries"]),
                CARD_WORKS,
                _lookup_card(entry["card"]),
                usage=_literature_usage(run, f"{tag}:lit:{i}", "screen", card=f"{tag}:{i}"),
            )
            for i, entry in enumerate(kept)
        ]
    )
    critic = (
        await run.step(f"{tag}:critic", _pick_critic, s, _families(s, [e["model"] for e in kept]))
        if kept
        else None
    )
    screens = await _gather(
        [
            run.llm(
                f"{tag}:screen:{i}",
                run.spec(
                    f"{tag}:screen:{i}",
                    "novelty_critic",
                    "novelty_critic.screen",
                    {
                        "card": card_text(entry["card"]),
                        "works": works_text(lit["works"]),
                        "n_anchors": n_anchors(),
                    },
                    NoveltyScreen,
                    "screen",
                    card=f"{tag}:{i}",
                    model_override=critic,
                ),
            )
            for i, (entry, lit) in enumerate(zip(kept, lits, strict=True))
        ]
    )
    screened: list[tuple[int, dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]] = []
    for i, (entry, lit, res) in enumerate(zip(kept, lits, screens, strict=True)):
        title = entry["card"]["title"]
        if res.get("error"):
            acc.dropped.append(
                {
                    "title": title,
                    "reason": "screen_failed",
                    "reason_text": t("explore.drop.screen_failed", run.locale),
                }
            )
            acc.dropped_count += 1
            findings.append(_finding("screen_failed", title=title, error=res["error"]["code"]))
            continue
        allowed = {w["key"] for w in lit["works"]}
        clean, discarded = sanitize_screen(
            res["output"], allowed, t("explore.scrubbed_reference", run.locale)
        )
        if discarded:
            findings.append(_finding("hallucinated_keys", count=len(discarded), title=title))
        screened.append((i, entry, lit, clean, res))

    # --- pre-verification scoring by the judge panel (paraphrased prompts)
    await run.stop_if_cancelled(f"{tag}:score:control")
    await run.progress(
        tag,
        "scoring",
        agents=[run.agent("judge", "scoring", cards=len(screened), judges=len(panel))] if screened else [],
    )
    judge_steps = []
    for i, entry, lit, clean, _res in screened:
        novelty_text = (
            f"n_score={clean['n_score']}; refuted_by={clean['refuted_by'] or 'none'}; {clean['rationale']}"
        )
        for j, member in enumerate(panel):
            name = f"{tag}:judge:{i}:{j}"
            judge_steps.append(
                run.llm(
                    name,
                    run.spec(
                        name,
                        "judge",
                        f"judge.score_v{j % 3 + 1}",
                        {
                            "card": card_text(entry["card"]),
                            "novelty": novelty_text,
                            "works": works_text(lit["works"]),
                            "constraints": st["constraints"],
                        },
                        JudgeScores,
                        "score",
                        card=f"{tag}:{i}",
                        model_override=member["model"],
                    ),
                )
            )
    settled = await asyncio.gather(*judge_steps, return_exceptions=True)
    stopped = next((r for r in settled if isinstance(r, BaseException)), None)
    if stopped is not None and not isinstance(stopped, BudgetExceeded):
        raise stopped
    judged = [r if isinstance(r, dict) else None for r in settled]

    # --- candidates (and immediate negative memory for gate failures)
    new_live = 0
    selected_ids = {sd["id"] for sd in context["subdirections"]}
    for n, (i, entry, lit, clean, res) in enumerate(screened):
        card = entry["card"]
        results = [r for r in judged[n * len(panel) : (n + 1) * len(panel)] if r is not None]
        if len(results) < len(panel):
            continue  # the budget ran out before the whole panel had judged this card
        judgements = [
            {**r, "family": r.get("family") or m["family"], "model": r.get("model") or m["model"]}
            for r, m in zip(results, panel, strict=True)
        ]
        allowed = {w["key"] for w in lit["works"]}
        n_cap = 0 if clean["refuted_by"] else int(clean["n_score"])
        scrubbed: list[str] = []
        scores = _build_scores(
            judgements,
            n_cap=n_cap,
            allowed=allowed,
            marker=t("explore.scrubbed_reference", run.locale),
            scrubbed=scrubbed,
        )
        if scrubbed:
            findings.append(_finding("hallucinated_keys", count=len(scrubbed), title=card["title"]))
        if scores is None:
            acc.dropped.append(
                {
                    "title": card["title"],
                    "reason": "scoring_failed",
                    "reason_text": t("explore.drop.scoring_failed", run.locale),
                }
            )
            acc.dropped_count += 1
            findings.append(_finding("scoring_failed", title=card["title"]))
            continue
        by_key = {w["key"]: w for w in lit["works"]}
        draft = {
            "title": card["title"],
            "problem": card["problem"],
            "hypothesis": card["hypothesis"],
            "motivation": card.get("motivation", ""),
            "closest_work": [_work_ref(by_key[c["key"]], c["differences"]) for c in clean["closest"]],
            "claimed_delta": card.get("claimed_delta", ""),
            "method": card["method"],
            "validation": {"kind": "undecided", "mve_plan": card.get("validation_idea", "")},
            "resources": {"datasets": list(card.get("datasets") or [])},
            "risks": list(card.get("risks") or []),
            "direction_id": card.get("subdirection") if card.get("subdirection") in selected_ids else None,
            "refuted_by": _work_ref(by_key[clean["refuted_by"]]) if clean["refuted_by"] else None,
        }
        provenance = {
            "models": list(
                dict.fromkeys(
                    [entry["model"], res["model"], *[j["model"] for j in judgements if j.get("output")]]
                )
            ),
            "prompts": list(
                dict.fromkeys(
                    [
                        entry["prompt_ref"],
                        res["prompt_ref"],
                        *[j["prompt_ref"] for j in judgements if j.get("output")],
                    ]
                )
            ),
            # the queries as sent, without broadened retries (later lookups reuse them as the point's
            # queries; the retries are in the job's findings / lookups)
            "search_queries": list(lit.get("queries", lit["outgoing"])),
            "traces": [x for x in [entry["trace_id"], res["trace_id"]] if x],
        }
        created = await run.step(
            f"{tag}:create:{i}",
            _create_candidate,
            s,
            {"draft": draft, "scores": scores, "provenance": provenance, "idem": run.idem(tag, "create", i)},
        )
        if created.get("error"):
            acc.dropped.append(
                {"title": card["title"], "reason": created["error"], "reason_text": created.get("message")}
            )
            acc.dropped_count += 1
            findings.append(_finding("create_failed", title=card["title"], error=created["error"]))
            continue
        pid = created["pid"]
        if created["archived"]:
            acc.negative.append(pid)
            acc.dropped_count += 1
            if clean["refuted_by"]:
                w = by_key[clean["refuted_by"]]
                findings.append(
                    _finding("refuted", point_id=pid, title=card["title"], key=w["key"], work=w["title"])
                )
            else:
                findings.append(
                    _finding(
                        "gate_failed", point_id=pid, title=card["title"], gates=",".join(created["failures"])
                    )
                )
        else:
            acc.points_added.append(pid)
            new_live += 1
            acc.added_count += 1
    if stopped is not None:
        raise stopped  # the cards that were judged completely are kept as candidates
    return new_live


async def _explore_round(
    run: _Run,
    rnd: int,
    panel: list[dict[str, Any]],
    *,
    resume_phase: str | None = None,
    prior_live: int = 0,
) -> int:
    """One round (EXPLORE-PIPELINE §2 steps 2-10). Returns the number of new live candidates
    (including live candidates an earlier interrupted attempt already created in this round).

    ``resume_phase``: when resuming an interrupted round whose candidates were already created,
    ``"selecting"`` skips layer 1 and runs selection + verification; ``"verifying"`` skips selection
    too and continues directly with the verification queue."""
    s = run.s
    st = run.acc.settings
    acc = run.acc
    tag = f"r{rnd}"
    findings: list[dict[str, Any]] = []
    new_live = prior_live

    if resume_phase is None:
        new_live += await _explore_generate(run, rnd, panel, findings)

    # --- layer 2: UCB selection + ageing
    if resume_phase in (None, "selecting"):
        await run.progress(tag, "selecting")
        sel = await run.step(f"{tag}:select", _select_candidates, s, rnd, st["top_k"], st["exploration_c"])
        applied = await run.step(f"{tag}:enqueue", _apply_selection, s, sel["selected"], run.idem(tag, "select"))
        for item in applied["aged_out"]:
            acc.dropped_count += 1
            findings.append(_finding("aged_out", point_id=item["pid"], pid=item["pid"], title=item["title"]))
        await run.findings(f"{tag}:findings", rnd, findings)

    # --- verification of queued points (auto mode)
    if st["verify_mode"] == "auto":
        queue = await run.step(
            f"{tag}:queue", _verification_queue, s, st["top_k"] + VERIFY_EXTRA_PER_ROUND, run.job_id
        )
        if queue:
            await run.progress(
                tag, "verifying", agents=[run.agent("judge", "verifying_queue", points=len(queue))]
            )
        for pid in queue:
            await run.control(f"{tag}:v:{pid}:control")
            outcome = await _verify_point(run, pid, f"{tag}:v:{pid}")
            acc.outcomes[pid] = outcome
            if outcome == "verified":
                acc.points_verified.append(pid)
    return new_live


async def _explore_body(run: _Run, params: ExploreParams) -> ExploreResult:
    s = run.s
    acc = run.acc
    start = await run.start()
    if start.get("terminal"):
        return _explore_result(
            run, start["terminal"] if start["terminal"] != "completed" else "done", "already_finished"
        )
    st = dict(await run.step("explore:settings", _explore_settings, s, params, start, run.job_id))
    acc.settings = st
    acc.added_count = st["points_added"]
    acc.dropped_count = st["points_dropped"]
    acc.idle_rounds = st["idle_rounds"]
    acc.rounds = st["start_round"] - 1
    run.max_rounds = st["max_rounds"]
    started = await run.ctx.now()
    acc.started_at = started.isoformat()
    await run.progress("explore", "starting", agents=[run.agent("orchestrator", "starting")])
    # a pause / cancel requested while the job was pending is honoured before any work is done
    await run.control("explore:control")
    # resolve the judge panel first: a routing problem fails the job before the user is asked anything
    panel = await run.step("explore:panel", _panel, s)
    st["panel"] = panel

    await _direction_gate(run)
    # the time window starts once the direction is settled: time spent waiting for the user's scope /
    # clarification answers is not exploration time
    window_start = await run.ctx.now()
    await _literature_watch(run, window_start)
    deadline = window_start + timedelta(hours=st["hours"])

    rnd = st["start_round"]
    while True:
        run.round = rnd
        await run.control(f"r{rnd}:control")
        now = await run.ctx.now()
        gate = await run.step(f"r{rnd}:gate", _budget_gate, s, run.job_id)
        verdict, reason = _decide(rnd, now, deadline, acc.idle_rounds, st, gate)
        acc.verdicts.append(verdict)
        if verdict == "paused":
            raise BudgetExceeded("budget exhausted", details=gate)
        if verdict == "done":
            acc.stop_reason = reason
            break
        resuming = rnd == st["start_round"]
        new_live = await _explore_round(
            run,
            rnd,
            panel,
            resume_phase=st.get("resume_phase") if resuming else None,
            prior_live=int(st.get("prior_round_live") or 0) if resuming else 0,
        )
        acc.idle_rounds = 0 if new_live else acc.idle_rounds + 1
        acc.rounds = rnd
        await run.progress(f"r{rnd}", "round_completed")
        rnd += 1

    run.round = acc.rounds
    await run.progress("explore", "reporting", agents=[run.agent("reporter", "reporting")])
    path = await _report(run, "done", acc.stop_reason)
    await run.progress("explore", "done", verdict="done")
    await run.set_state("explore:completed", JobState.COMPLETED, acc.stop_reason)
    result = _explore_result(run, "done", acc.stop_reason)
    result.report_path = path
    return result


def _budget_gate(s: ExploreServices, job_id: str) -> dict[str, Any]:
    project = s.budget.status("project")
    job = s.budget.status("job", job_id)
    scope = "project" if project.exhausted else "job" if job.exhausted else None
    return {"exhausted": scope is not None, "scope": scope, "spent": round(job.spent, 6)}


def _decide(
    rnd: int, now: datetime, deadline: datetime, idle: int, st: dict[str, Any], gate: dict[str, Any]
) -> tuple[str, str | None]:
    """Round verdict of the /goal contract: ``done`` / ``continue`` / ``paused``."""
    if rnd > st["max_rounds"]:
        return "done", "max_rounds"
    if now >= deadline:
        return "done", "time_window"
    if idle >= st["idle_rounds_stop"]:
        return "done", "idle"
    if gate["exhausted"]:
        return "paused", "budget"
    return "continue", None


def _explore_result(
    run: _Run, outcome: str, reason: str | None, question_ids: Sequence[str] = ()
) -> ExploreResult:
    acc = run.acc
    return ExploreResult(
        job_id=run.job_id,
        outcome=outcome,
        reason=reason,
        rounds=acc.rounds,
        points_added=list(acc.points_added),
        points_verified=list(acc.points_verified),
        summary={
            "attempt": run.attempt,
            "outcomes": dict(acc.outcomes),
            "verdicts": list(acc.verdicts),
            "dropped": len(acc.dropped),
            "negative_memory": list(acc.negative),
            "question_ids": list(dict.fromkeys([*acc.question_ids, *question_ids])),
        },
    )


# ============================================================================================
# public pipelines
# ============================================================================================


async def explore_pipeline(
    ctx: JobContext, services: ExploreServices, params: ExploreParams
) -> ExploreResult:
    """Multi-round autonomous exploration (EXPLORE-PIPELINE §2) for ``params.job_id``."""
    services = services.for_task(params.models)
    run = _Run(ctx, services, params.job_id, "explore")

    def make(outcome: str, reason: str | None, question_ids: Sequence[str] = ()) -> ExploreResult:
        return _explore_result(run, outcome, reason, question_ids)

    return await _guard(run, lambda: _explore_body(run, params), make)


async def verify_pipeline(ctx: JobContext, services: ExploreServices, params: VerifyParams) -> VerifyResult:
    """Verify the given points (quick depth = literature + reasoning, EXPLORE-PIPELINE §3)."""
    services = services.for_task(params.models)
    run = _Run(ctx, services, params.job_id, "verify")
    s = services
    outcomes: dict[str, str] = {}

    def make(outcome: str, reason: str | None, question_ids: Sequence[str] = ()) -> VerifyResult:
        return VerifyResult(
            job_id=params.job_id,
            outcome=outcome,
            reason=reason,
            outcomes=dict(outcomes),
            summary={"question_ids": list(dict.fromkeys([*run.acc.question_ids, *question_ids]))},
        )

    async def body() -> VerifyResult:
        start = await run.start()
        if start.get("terminal"):
            return make(start["terminal"], "already_finished")
        st = dict(
            await run.step(
                "verify:settings", _verification_settings, s, params.depth, revise=params.revise,
                resume_job_id=run.job_id if run.attempt else None,
            )
        )
        run.acc.settings = st
        st["panel"] = await run.step("verify:panel", _panel, s)
        run.max_rounds = 1
        await run.progress(
            "verify",
            "verifying",
            agents=[run.agent("judge", "verifying_queue", points=len(dict.fromkeys(params.point_ids)))],
        )
        for k, pid in enumerate(dict.fromkeys(params.point_ids)):
            await run.control(f"v{k}:control")
            if pid in st.get("finished", {}):
                outcomes[pid] = st["finished"][pid]
                if outcomes[pid] == "verified":
                    run.acc.points_verified.append(pid)
                continue
            prep = await run.step(
                f"v{k}:request",
                _request_verification,
                s,
                pid,
                run.idem("v", k, "request"),
                revise=params.revise,
            )
            if prep.get("error"):
                outcomes[pid] = prep["error"]
                continue
            outcomes[pid] = await _verify_point(
                run, pid, f"v{k}:{pid}", start_with_revise=bool(params.revise)
            )
            if outcomes[pid] == "verified":
                run.acc.points_verified.append(pid)
        await run.progress("verify", "done", verdict="done")
        await run.set_state("verify:completed", JobState.COMPLETED)
        return make("done", None)

    return await _guard(run, body, make)


def _request_verification(
    s: ExploreServices, pid: str, idem: str, *, revise: bool = False
) -> dict[str, Any]:
    if not s.points.exists(pid):
        return {"error": "not_found"}
    if revise:
        point = s.points.get(pid)
        if point.status in (PointStatus.QUEUED, PointStatus.VERIFYING) and revision_pending(point):
            return {"status": point.status.value, "already_revised": True}
        try:
            p = s.points.request_verification(
                pid, actor=Actor.system("verify"), reason="revise_requested", idem=idem, revise=True
            )
        except PointReviseRefused as exc:
            return {"error": f"refused:{exc.reason}"}
        except InvalidTransition as exc:
            return {"error": f"skipped:{exc.status}"}
        return {"status": p.status.value}
    try:
        p = s.points.request_verification(pid, actor=Actor.system("verify"), reason="verify_job", idem=idem)
    except InvalidTransition as exc:
        return {"error": f"skipped:{exc.status}"}
    return {"status": p.status.value}


# ============================================================================================
# re-score (plan §5.20)
# ============================================================================================


def _rescore_settings(s: ExploreServices, params: RescoreParams, job_id: str) -> dict[str, Any]:
    cfg = s.workspace.config
    if params.budget is not None:
        status = s.budget.status("job", job_id)
        if status.limit_source != "set":
            s.budget.set_limit(
                "job", job_id, float(params.budget), cfg.budget.currency, actor=Actor.user(), idem=f"{job_id}:budget"
            )
    return {**common_settings(s, None), "budget": params.budget}


def _rescore_check(s: ExploreServices, pid: str) -> str | None:
    """Why ``pid`` is not re-scored now (``None``: it is). Checked when the job reaches the point: it
    may have been verified, archived or re-scored since the job was started."""
    point = s.points.get(pid) if s.points.exists(pid) else None
    return rescore_plan([point] if point is not None else [], [pid]).skipped.get(pid)


def _record_rescore(s: ExploreServices, pid: str, scores: dict[str, Any], idem: str) -> dict[str, Any]:
    """Record the new scores under the current rubric. The evidence-strength score (E) and the rigor
    checklist come from experiments, not from the panel: the reducer derives E from recorded evidence,
    and an E without such evidence (older logs) is carried over unchanged. Read and written in one
    transaction, so evidence recorded or voided meanwhile counts."""
    with s.workspace.transaction():
        p = s.points.get(pid)
        carried = dict(scores)
        if p.experiment_evidence is None and Dimension.E in p.scores and "E" not in carried:
            carried["E"] = p.scores[Dimension.E].model_dump(mode="json")
        s.points.record_scores(pid, carried, RUBRIC_VERSION, actor=Actor.agent("judge"), idem=idem)
    return {"rubric_version": RUBRIC_VERSION}


async def _rescore_point(run: _Run, pid: str, tag: str) -> str:
    """Judge one point again under the current rubric: literature lookup, novelty screen, judge panel
    (EXPLORE-PIPELINE §3 steps 1-3, nothing else: no reasoning verification, no venue assessment, the
    status stays). Returns ``rescored`` / ``skipped:<reason>`` / ``error``."""
    s = run.s
    st = run.acc.settings
    reason = await run.step(f"{tag}:check", _rescore_check, s, pid)
    if reason:
        return f"skipped:{reason}"
    snap = await run.step(f"{tag}:load", _load_point, s, pid)
    if snap is None:
        return "skipped:not_found"
    lit = await run.step(
        f"{tag}:lit",
        _card_literature,
        s,
        verify_queries(snap, language=st.get("retrieval_language")),
        VERIFY_WORKS,
        _lookup_card(snap),
        usage=_literature_usage(run, f"{tag}:lit", RESCORE_STAGE, pid),
    )
    works = lit["works"]
    allowed = {w["key"] for w in works}
    critic = await run.step(f"{tag}:critic", _pick_critic, s, _families(s, snap["models"]))
    card = card_text(snap)
    screen_res = await run.llm(
        f"{tag}:screen",
        run.spec(
            f"{tag}:screen",
            "novelty_critic",
            "novelty_critic.screen",
            {"card": card, "works": works_text(works), "n_anchors": n_anchors()},
            NoveltyScreen,
            RESCORE_STAGE,
            point_id=pid,
            model_override=critic,
        ),
    )
    if screen_res.get("error"):
        return "error"
    marker = t("explore.scrubbed_reference", run.locale)
    screen, discarded = sanitize_screen(screen_res["output"], allowed, marker)
    findings: list[dict[str, Any]] = []
    if discarded:
        findings.append(_finding("hallucinated_keys", point_id=pid, count=len(discarded), title=snap["title"]))
    n_cap = 0 if screen["refuted_by"] else int(screen["n_score"])
    novelty_text = (
        f"n_score={screen['n_score']}; refuted_by={screen['refuted_by'] or 'none'}; {screen['rationale']}"
    )
    panel = st["panel"]
    judge_specs = []
    for j, member in enumerate(panel):
        name = f"{tag}:judge:{j}"
        judge_specs.append(
            run.llm(
                name,
                run.spec(
                    name,
                    "judge",
                    f"judge.score_v{j % 3 + 1}",
                    {"card": card, "novelty": novelty_text, "works": works_text(works), "constraints": st["constraints"]},
                    JudgeScores,
                    RESCORE_STAGE,
                    point_id=pid,
                    model_override=member["model"],
                ),
            )
        )
    judged = await _gather(judge_specs)
    judgements = [
        {**r, "family": r.get("family") or member["family"], "model": r.get("model") or member["model"]}
        for r, member in zip(judged, panel, strict=True)
    ]
    scrubbed: list[str] = []
    built = _build_scores(judgements, n_cap=n_cap, allowed=allowed, marker=marker, scrubbed=scrubbed)
    if scrubbed:
        findings.append(_finding("hallucinated_keys", point_id=pid, count=len(scrubbed), title=snap["title"]))
    if built is None:
        findings.append(_finding("scoring_failed", point_id=pid, title=snap["title"]))
        await run.findings(f"{tag}:findings", None, findings)
        return "error"
    await run.step(f"{tag}:record", _record_rescore, s, pid, built, run.idem(tag, "record"))
    await run.findings(f"{tag}:findings", None, findings)
    return "rescored"


async def rescore_pipeline(ctx: JobContext, services: ExploreServices, params: RescoreParams) -> RescoreResult:
    """Re-score points whose scores use an older rubric (plan §5.20; ``orange point rescore``). A point
    whose own budget runs out is skipped (outcome ``budget``); a job or project budget pauses the job."""
    run = _Run(ctx, services, params.job_id, "rescore")
    s = services
    outcomes: dict[str, str] = {}

    def make(outcome: str, reason: str | None, question_ids: Sequence[str] = ()) -> RescoreResult:
        return RescoreResult(
            job_id=params.job_id,
            outcome=outcome,
            reason=reason,
            outcomes=dict(outcomes),
            summary={"rescored": sum(1 for o in outcomes.values() if o == "rescored")},
        )

    async def body() -> RescoreResult:
        start = await run.start()
        if start.get("terminal"):
            return make(start["terminal"], "already_finished")
        st = dict(await run.step("rescore:settings", _rescore_settings, s, params, run.job_id))
        run.acc.settings = st
        st["panel"] = await run.step("rescore:panel", _panel, s)
        run.max_rounds = 1
        ids = list(dict.fromkeys(params.point_ids))
        await run.progress("rescore", "rescoring", agents=[run.agent("judge", "rescoring", points=len(ids))])
        for k, pid in enumerate(ids):
            await run.control(f"s{k}:control")
            tag = f"s{k}:{pid}"
            try:
                outcomes[pid] = await _rescore_point(run, pid, tag)
            except BudgetExceeded as exc:
                if not point_budget_exhausted(exc, pid):
                    raise
                outcomes[pid] = "budget"
                details = exc.details or {}
                await run.findings(
                    f"{tag}:budget:findings",
                    None,
                    [
                        _finding(
                            "point_budget",
                            point_id=pid,
                            pid=pid,
                            title=s.points.get(pid).title if s.points.exists(pid) else pid,
                            spent=details.get("spent"),
                            limit=details.get("limit"),
                            currency=details.get("currency"),
                        )
                    ],
                )
        await run.progress("rescore", "done", verdict="done")
        await run.set_state("rescore:completed", JobState.COMPLETED)
        return make("done", None)

    return await _guard(run, body, make)


# ============================================================================================
# venue assessment on demand / fine assessment after selection (plan D11a option C, §5.4)
# ============================================================================================

#: Outcomes of an assessed target that are verdict levels (the others: ``failed:…``, ``skipped:…``, ``budget``).
_LEVELS = frozenset(level.value for level in VerdictLevel)


def _assess_panel(s: ExploreServices) -> list[dict[str, Any]]:
    """The judge panel as extra judges of a fine assessment; ``[]`` when it cannot be built (the
    ``venue_assessor`` models still judge: a routing gap never fails the job)."""
    _preflight_prices(s, "venue_assessor")
    try:
        return _panel(s)
    except PriceUnknown:
        raise
    except OrangeError as exc:
        log.info("assess: no judge panel (%s); the venue_assessor models judge alone", exc.code)
        return []


def _assess_point_like(point: Any) -> dict[str, Any]:
    """What the assessor sees of a point (the fields verification passes, from the current point)."""
    return {
        "id": point.id,
        "title": point.title,
        "problem": point.problem,
        "hypothesis": point.hypothesis,
        "method": point.method,
        "claimed_increment": point.claimed_delta,
        "scores": {} if is_legacy(point) else {d.value: sc.value for d, sc in point.scores.items()},
        "closest_work": [w.model_dump(mode="json") for w in point.closest_work],
        **assessment_evidence(point),
    }


def _evidence_stamp(point: Any) -> str:
    """``recorded_seq:void_count`` of the point's evidence, plus ``:card`` once the claim changed (``""``
    without evidence, design §7): a recording, a void or such an edit during a job changes it, so the
    job does not record its verdicts over newer ones."""
    evidence = point.experiment_evidence
    if evidence is None:
        return ""
    return f"{evidence.recorded_seq}:{len(evidence.void_runs)}" + (":card" if evidence.card_changed else "")


def _assess_record_idem(job_id: str, attempt: int, tag: str, target: str) -> str:
    """Idempotency key of the event that records ``target``'s verdict in attempt ``attempt`` of an assess
    job (target-based, so a later attempt finds it whatever the order of the targets)."""
    return f"{job_id}:a{attempt}:{tag}:record:{target}"


def _assessed_earlier(
    s: ExploreServices, job_id: str | None, attempt: int, tag: str, targets: Sequence[str]
) -> dict[str, str]:
    """``{target: level}`` of the targets an earlier attempt of this job recorded already (a paused, budget-
    paused or orphaned job that is resumed does not assess or charge them again)."""
    from orange_core.venues.save_rule import same_target

    if not job_id or attempt <= 0:
        return {}
    done: dict[str, str] = {}
    for target in targets:
        for n in range(attempt - 1, -1, -1):  # the newest attempt that recorded it
            event = s.workspace.events.get_by_idem(_assess_record_idem(job_id, n, tag, target))
            if event is None:
                continue
            verdicts = (event.data or {}).get("verdicts") or []
            level = next(
                (v.get("level") for v in verdicts if same_target(str(v.get("target_id") or ""), target)), None
            )
            if level:
                done[target] = str(level)
                break
    return done


def _assess_load(
    s: ExploreServices,
    pid: str,
    targets: list[str] | None,
    job_id: str | None = None,
    attempt: int = 0,
    tag: str = "",
) -> dict[str, Any]:
    """Re-check that ``pid`` can be assessed now (its status may have changed since the job started) and
    resolve its targets: the named ones (unknown → ``unknown``), else :func:`default_targets`. ``done``: the
    targets an earlier attempt of this job assessed and recorded already, with their level."""
    from orange_core.explore.assess_job import assess_skip_reason, default_targets, resolve_targets

    point = s.points.get(pid) if s.points.exists(pid) else None
    reason = assess_skip_reason(point)
    if reason is not None or point is None:
        return {"skip": reason or "not_found"}
    if targets:
        resolved, unknown = resolve_targets(s.venues, targets)
    else:
        resolved, unknown = default_targets(point, s.workspace.config, s.venues), []
    return {
        "point": _assess_point_like(point),
        "title": point.title,
        "targets": resolved,
        "unknown": unknown,
        "done": _assessed_earlier(s, job_id, attempt, tag, resolved),
        "evidence_stamp": _evidence_stamp(point),
    }


def _outdate_changed_profiles(s: ExploreServices, pid: str) -> None:
    s.venues.refresh()
    s.points.outdate_profile_verdicts(s.venues, [pid])


def _record_assessed(
    s: ExploreServices, pid: str, verdict: dict[str, Any], idem: str, evidence_stamp: str | None = None
) -> dict[str, Any]:
    """Record one target's verdict (``point.venue_assessed`` replaces the earlier verdict of that target).
    ``evidence_stamp``: what :func:`_assess_load` saw (``None`` = do not check, for snapshots recorded
    before the stamp existed); when the point's stamp differs, nothing is recorded and the target's
    outcome is ``skipped:evidence_changed`` (design §7)."""
    with s.workspace.transaction():  # the comparison and the recording see the same, current state
        if not s.points.exists(pid):
            return {"recorded": False}
        if evidence_stamp is not None and _evidence_stamp(s.points.get(pid)) != evidence_stamp:
            return {"recorded": False, "reason": "evidence_changed"}
        s.points.record_venue_verdicts(pid, [verdict], actor=Actor.agent("venue_assessor"), idem=idem)
        _outdate_changed_profiles(s, pid)  # the profile may have changed while the judges worked
    return {"recorded": True}


async def _assess_point(
    run: _Run, pid: str, tag: str, targets: list[str] | None, panel: list[dict[str, Any]], per: dict[str, str]
) -> None:
    """Assess one point against its targets, one durable step per target plus one to record the verdict.
    Fills ``per`` (target → outcome).

    A resumed job (a pause, a job / project budget pause, an orphan resume: a new workflow, attempt + 1) does
    not assess a target again that an earlier attempt of the same job recorded: its outcome is the recorded
    level, with no new call, charge, event or finding. Failed targets and targets not reached are assessed."""
    s = run.s
    st = run.acc.settings
    job_id = run.job_id if run.has_job else None
    loaded = await run.step(f"{tag}:load", _assess_load, s, pid, targets, job_id, run.attempt, tag)
    if loaded.get("skip"):
        per["*"] = f"skipped:{loaded['skip']}"
        return
    for text in loaded.get("unknown") or []:
        per[text] = "skipped:venue_not_found"
    ids: list[str] = list(loaded.get("targets") or [])
    if not ids:
        if not per:
            per["*"] = "skipped:no_targets"
        return
    done: dict[str, str] = dict(loaded.get("done") or {})
    for target in ids:
        if target in done:
            per[target] = done[target]
    todo = [target for target in ids if target not in done]
    if not todo:
        return
    await run.progress(
        tag, "assessing", agents=[run.agent("venue_assessor", "assessing", point_id=pid, targets=len(todo))]
    )
    extra = [m["model"] for m in panel]
    findings: list[dict[str, Any]] = []
    try:
        for j, target in enumerate(ids):
            if target in done:
                continue  # recorded by an earlier attempt of this job
            name = f"{tag}:venue:{j}"
            res = await run.step(
                name,
                _assess_venue,
                s,
                {
                    "target": target,
                    "point": loaded["point"],
                    "locale": run.locale,
                    "job_id": run.job_id if run.has_job else None,
                    "point_id": pid,
                    "idem": run.idem(name),
                    "extra_models": extra,
                    "systems": list(st.get("systems") or []),
                },
            )
            verdict = res.get("verdict")
            if not verdict:
                per[target] = f"failed:{res.get('error') or 'error'}"
                findings.append(_finding("venue_failed", point_id=pid, target=target, error=res.get("error")))
                continue
            recorded = await run.step(
                f"{tag}:record:{j}",
                _record_assessed,
                s,
                pid,
                verdict,
                _assess_record_idem(run.job_id, run.attempt, tag, target),
                loaded.get("evidence_stamp"),
            )
            if recorded.get("reason") == "evidence_changed":
                per[target] = "skipped:evidence_changed"
                continue
            per[target] = str(verdict.get("level"))
            findings.append(
                _finding(
                    "venue_assessed",
                    point_id=pid,
                    pid=pid,
                    title=loaded.get("title") or pid,
                    target=target,
                    level=str(verdict.get("level")),
                )
            )
    except BudgetExceeded as exc:
        if point_budget_exhausted(exc, pid):
            for target in ids:
                per.setdefault(target, "budget")
        await run.findings(f"{tag}:findings", None, findings)
        raise
    await run.findings(f"{tag}:findings", None, findings)


async def assess_pipeline(ctx: JobContext, services: ExploreServices, params: AssessParams) -> AssessResult:
    """Assess points against venues (plan D11a option C, §5.4 items 2–3; ``orange point assess``,
    ``POST …/points:assess``, the fine assessment after selection). Every judge of the panel plus the
    ``venue_assessor`` models judge each target (a fine assessment). Verdicts only: no status change. A point
    whose own budget runs out stops (its remaining targets: ``budget``); a job or project budget pauses the
    job."""
    services = services.for_task(params.models)
    run = _Run(ctx, services, params.job_id, "assess")
    s = services
    outcomes: dict[str, dict[str, str]] = {}

    def make(outcome: str, reason: str | None, question_ids: Sequence[str] = ()) -> AssessResult:
        assessed = sum(1 for per in outcomes.values() for o in per.values() if o in _LEVELS)
        return AssessResult(
            job_id=params.job_id,
            outcome=outcome,
            reason=reason,
            outcomes={pid: dict(per) for pid, per in outcomes.items()},
            summary={"assessed": assessed, "points": len(outcomes), "trigger": params.trigger},
        )

    async def body() -> AssessResult:
        start = await run.start()
        if start.get("terminal"):
            return make(start["terminal"], "already_finished")
        st = dict(await run.step("assess:settings", _rescore_settings, s, params, run.job_id))
        run.acc.settings = st
        panel = await run.step("assess:panel", _assess_panel, s)
        run.max_rounds = 1
        ids = list(dict.fromkeys(params.point_ids))
        await run.progress(
            "assess", "assessing", agents=[run.agent("venue_assessor", "assessing_points", points=len(ids))]
        )
        for k, pid in enumerate(ids):
            await run.control(f"a{k}:control")
            tag = f"a{k}:{pid}"
            per = outcomes.setdefault(pid, {})
            try:
                await _assess_point(run, pid, tag, params.targets, panel, per)
            except BudgetExceeded as exc:
                if not point_budget_exhausted(exc, pid):
                    raise
                details = exc.details or {}
                await run.findings(
                    f"{tag}:budget:findings",
                    None,
                    [
                        _finding(
                            "point_budget",
                            point_id=pid,
                            pid=pid,
                            title=s.points.get(pid).title if s.points.exists(pid) else pid,
                            spent=details.get("spent"),
                            limit=details.get("limit"),
                            currency=details.get("currency"),
                        )
                    ],
                )
        await run.progress("assess", "done", verdict="done")
        await run.set_state("assess:completed", JobState.COMPLETED)
        return make("done", None)

    return await _guard(run, body, make)


# ============================================================================================
# literature watch (plan §5.2 stale reason ``new_literature``)
# ============================================================================================

#: Statuses whose points the literature watch re-checks: a verification conclusion is at stake.
WATCH_STATUSES = (PointStatus.VERIFIED, PointStatus.SELECTED, PointStatus.IN_PROGRESS)
#: N at or below this in a screen against the new works alone ⇒ the point collides with them.
WATCH_COLLISION_N = 1


def _watch_since(point: Any) -> datetime | None:
    """Since when the literature of ``point`` is known: its last literature check, else the last time it
    was verified, else its creation."""
    if point.literature_checked_at is not None:
        return point.literature_checked_at
    verified = [h.ts for h in point.history if h.to is PointStatus.VERIFIED and getattr(h, "ts", None)]
    return max(verified) if verified else point.created_at


def watch_candidates(points: Iterable[Any], now: datetime, *, limit: int, days: int) -> list[dict[str, Any]]:
    """Points the literature watch re-checks now (at most ``limit``, least recently checked first):
    verified / selected / in progress, not archived, not already stale for new literature, and whose
    literature is older than ``days`` days (:func:`_watch_since`: the last check, else the last
    verification, else the creation; a point with no known time is due)."""
    if limit <= 0:
        return []
    due: list[tuple[datetime, str, dict[str, Any]]] = []
    for p in points:
        if p.status not in WATCH_STATUSES or "new_literature" in p.flags.stale_reasons:
            continue
        since = _watch_since(p)
        if since is not None and now - since < timedelta(days=days):
            continue
        known = {w.key for w in p.closest_work}
        if p.refuted_by is not None:
            known.add(p.refuted_by.key)
        stamp = since or datetime.min.replace(tzinfo=now.tzinfo)
        due.append((stamp, p.id, {"id": p.id, "since_year": since.year if since else None, "known": sorted(known)}))
    due.sort(key=lambda d: (d[0], d[1]))
    return [d[2] for d in due[:limit]]


def _watch_pick(s: ExploreServices, now_iso: str, limit: int, days: int) -> list[dict[str, Any]]:
    return watch_candidates(s.points.all(), datetime.fromisoformat(now_iso), limit=limit, days=days)


def new_works(works: Sequence[dict[str, Any]], known: Iterable[str], since_year: int | None) -> list[dict[str, Any]]:
    """Works of a lookup that are new for a point: not among the works it was judged against, and
    published in or after the year its literature was last known (works without a year are kept out:
    an undated work cannot be shown to be new)."""
    seen = set(known)
    out = []
    for w in works:
        year = w.get("year")
        if w["key"] in seen or not isinstance(year, int):
            continue
        if since_year is not None and year < since_year:
            continue
        out.append(w)
    return out


def _record_watch(s: ExploreServices, pid: str, payload: dict[str, Any], idem: str) -> dict[str, Any]:
    if not s.points.exists(pid):
        return {"recorded": False}
    p = s.points.record_literature_check(
        pid,
        new_keys=payload.get("new_keys") or (),
        collided=bool(payload.get("collided")),
        work=payload.get("key"),  # the event carries the work key; its title is only in the finding
        idem=idem,
    )
    return {"recorded": True, "stale": p.flags.stale}


async def _watch_point(run: _Run, item: dict[str, Any], tag: str) -> str:
    """Re-check one point against the literature published since it was judged; returns ``clear`` /
    ``collided`` / ``error``."""
    s = run.s
    pid = item["id"]
    snap = await run.step(f"{tag}:load", _load_point, s, pid)
    if snap is None:
        return "error"
    lit = await run.step(
        f"{tag}:lit",
        _card_literature,
        s,
        verify_queries(snap, language=run.acc.settings.get("retrieval_language")),
        VERIFY_WORKS,
        _lookup_card(snap),
        usage=_literature_usage(run, f"{tag}:lit", "literature_watch", pid),
    )
    if lookup_failed(lit):
        return "error"  # no answer from the literature services: checked next time
    fresh = new_works(lit["works"], item.get("known") or [], item.get("since_year"))
    payload: dict[str, Any] = {"new_keys": [w["key"] for w in fresh], "collided": False}
    if fresh:
        critic = await run.step(f"{tag}:critic", _pick_critic, s, _families(s, snap["models"]))
        screen_res = await run.llm(
            f"{tag}:screen",
            run.spec(
                f"{tag}:screen",
                "novelty_critic",
                "novelty_critic.screen",
                {"card": card_text(snap), "works": works_text(fresh), "n_anchors": n_anchors()},
                NoveltyScreen,
                "literature_watch",
                point_id=pid,
                model_override=critic,
            ),
        )
        if screen_res.get("error"):
            return "error"
        allowed = {w["key"] for w in fresh}
        screen, _ = sanitize_screen(screen_res["output"], allowed, t("explore.scrubbed_reference", run.locale))
        refuted = screen["refuted_by"] if screen["refuted_by"] in allowed else None
        if refuted or int(screen["n_score"]) <= WATCH_COLLISION_N:
            by_key = {w["key"]: w for w in fresh}
            closest = refuted or next((c["key"] for c in screen["closest"] if c["key"] in allowed), fresh[0]["key"])
            payload.update({"collided": True, "work": by_key[closest]["title"], "key": closest})
    await run.step(f"{tag}:record", _record_watch, s, pid, payload, run.idem(tag, "record"))
    if payload["collided"]:
        await run.findings(
            f"{tag}:findings",
            None,
            [
                _finding(
                    "literature_collision",
                    point_id=pid,
                    pid=pid,
                    title=snap["title"],
                    work=payload["work"],
                    key=payload["key"],
                )
            ],
        )
        return "collided"
    return "clear"


async def _literature_watch(run: _Run, now: datetime) -> None:
    """Before the first round of an exploration: re-check a few verified / selected / in-progress points
    against newly published literature (``[explore] literature_watch_points`` points not checked in the
    last ``literature_watch_days`` days). A collision flags the point ``stale`` (reason
    ``new_literature``): its verification conclusion is no longer trusted until it is verified again.
    A point's own budget running out skips it, and so does a literature or model failure (the point is
    looked at again next time); a job or project budget pauses the job as everywhere."""
    st = run.acc.settings
    limit = int(st.get("watch_points") or 0)
    if limit <= 0 or st.get("start_round", 1) != 1 or st.get("watch_done"):
        return  # runs recorded before the watch existed replay without it; a resumed run already did it
    picks = await run.step("watch:pick", _watch_pick, run.s, now.isoformat(), limit, int(st.get("watch_days") or 30))
    if not picks:
        return
    await run.progress("watch", "watching", agents=[run.agent("novelty_critic", "watching", points=len(picks))])
    for k, item in enumerate(picks):
        tag = f"watch:{k}:{item['id']}"
        try:
            await _watch_point(run, item, tag)
        except BudgetExceeded as exc:
            if not point_budget_exhausted(exc, item["id"]):
                raise


async def scan_pipeline(ctx: JobContext, services: ExploreServices, params: ScanParams) -> ScanResult:
    """Domain scan of a (coarse) direction: retrieval + synthesis + scope question (EXPLORE-PIPELINE §1)."""
    services = services.for_task(params.models)
    run = _Run(ctx, services, params.job_id, "scan")
    result: dict[str, Any] = {}

    def make(outcome: str, reason: str | None, question_ids: Sequence[str] = ()) -> ScanResult:
        return ScanResult(
            job_id=params.job_id,
            outcome=outcome,
            reason=reason,
            subdirections=list(result.get("subdirections") or []),
            question_id=result.get("question_id"),
            summary={"question_ids": list(question_ids)},
        )

    async def body() -> ScanResult:
        start = await run.start()
        if start.get("terminal"):
            return make(start["terminal"], "already_finished")
        run.acc.settings = dict(await run.step("scan:settings", common_settings, services, None))
        run.max_rounds = 1
        d = await run.step("scan:read", _read_direction, services)
        if not (d["text"] or "").strip() or not d["sha"]:
            raise _Blocked("direction_missing")
        result.update(await _scan(run, d["text"], d["sha"], "scan"))
        await run.progress("scan", "done", verdict="done")
        await run.set_state("scan:completed", JobState.COMPLETED)
        return make("done", None)

    return await _guard(run, body, make)


async def analyze_direction_pipeline(
    ctx: JobContext, services: ExploreServices, params: AnalyzeParams
) -> AnalyzeResult:
    """Clarification checklist of the current direction (EXPLORE-PIPELINE §1): ``coarse`` /
    ``detailed``; for a detailed direction one blocking question per missing item.

    The ``analyze`` job (``JobKind.ANALYZE``) that ``PUT /direction`` starts when the text changed.
    Only the *current* text is recorded: when the text changed again meanwhile the result is dropped
    (outcome ``done``, reason ``superseded``; the newer edit has its own analysis), and an analysis
    already recorded for the text (e.g. by an exploration's direction gate) is reused."""
    services = services.for_task(params.models)
    run = _Run(ctx, services, params.job_id, "analyze")
    result: dict[str, Any] = {}

    def make(outcome: str, reason: str | None, question_ids: Sequence[str] = ()) -> AnalyzeResult:
        qids = list(dict.fromkeys([*(result.get("questions") or {}).values(), *question_ids]))
        return AnalyzeResult(
            job_id=params.job_id,
            outcome=outcome,
            reason=reason,
            kind=result.get("kind"),
            missing=list(result.get("missing") or []),
            question_ids=qids,
        )

    async def body() -> AnalyzeResult:
        start = await run.start()
        if start.get("terminal"):
            return make(start["terminal"], "already_finished")
        run.acc.settings = dict(await run.step("analyze:settings", common_settings, services, None))
        run.max_rounds = 1
        d = await run.step("analyze:read", _read_direction, services)
        if not (d["text"] or "").strip() or not d["sha"]:
            raise _Blocked("direction_missing")
        await run.progress("analyze", "clarifying", agents=[run.agent("direction_clarifier", "clarifying")])
        res = await _analyze(run, d["text"], d["sha"], "analyze", only_current=True)
        if "needs_input" in res:
            raise _Blocked("question_open", [res["needs_input"]])
        reason = "superseded" if res.get("superseded") else None
        if not res.get("superseded"):
            result.update(res)
        await run.progress("analyze", "done", verdict="done")
        await run.set_state("analyze:completed", JobState.COMPLETED, reason)
        return make("done", reason)

    return await _guard(run, body, make)
