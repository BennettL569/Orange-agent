"""Query helpers for the explore pipeline (plan §5.5): build a small set of literature queries from an
idea card, and collect cheap novelty candidates (the fused top results of every query).

**Short, diverse queries.** OpenAlex (``search.title_and_abstract``), arXiv (``all:"…" AND …``) and dblp
require *every* keyword of a query, so one long keyword list finds nothing at all, while Crossref ranks
anything sharing a single word. :func:`build_queries` therefore writes several short queries (3–5 key
terms, default 4) that look at an idea from different sides — its title, its central terms, method ×
problem, the method, the problem, the claimed delta, explicit keywords — instead of one long list.
Key terms are chosen by a transparent score: the weights of the card fields a term occurs in (title,
method and claimed delta name the idea; the problem mostly its context) times its specificity. A term
counts the fields it recurs in only if it is specific; generic research vocabulary
(:data:`GENERIC_TERMS`: closed categories — research procedure, evaluation, quantity, comparison and
time words — written for no particular card) and bare quantities rank last.

The heuristics have no corpus statistics behind them (no word-frequency data ships with Orange, and
term-by-term frequency lookups would multiply the requests of every check); they were checked on the
v0 novelty sets, which are therefore a *development* set for this module (``evals/README.md``).

**Fused retrieval.** :func:`cheap_novelty_candidates` runs every query, broadens a query that a source
answered with nothing (its weakest term is dropped, once), and ranks the merged pool by standard
reciprocal rank fusion (Cormack et al. 2009: ``Σ 1 / (60 + rank)`` over every (query, source) answer,
all sources weighted alike) — except that the first answer of every (query, source) list is placed
before everything else (still in fused order): a work one search engine ranks first for one facet of
the idea is never buried by works that several facets find in the middle of their lists. Citations
only break ties. Credit-metered services (OpenAlex: 10 credits per search, 1000 per day without a key)
receive only the first ``metered_searches`` searches of a call, with a deeper result list.

Privacy: every query is built by :func:`~orange_core.literature.keywords.extract_keywords` — only
keywords of the card leave the machine — and :meth:`LiteratureService.search` reduces them again in
``keywords_only`` mode. British spellings are sent in their American form
(:func:`~orange_core.literature._text.us_spelling`), the one exception to "every sent term is a
substring of the input". What a lookup exposes: :func:`build_queries` sends at most ``max_queries`` ×
``max_terms`` distinct terms (6 × 4 in the verify pipeline) chosen to be the idea's most specific
words, from the title, the problem, the method **and the claimed delta**; a broadened retry sends a
subset of a query already sent, never a new term.

The pipeline calls these inside ``ctx.step`` (HTTP is a side effect); results are Pydantic models, so
``model_dump(mode="json")`` makes them step-serialisable.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from orange_core.literature._text import light_stem, us_spelling
from orange_core.literature.errors import InvalidQuery, LiteratureError, PrivacyRestricted
from orange_core.literature.keywords import extract_keywords, normalize_query
from orange_core.literature.matching import group_duplicates
from orange_core.literature.model import Work, merge_works

if TYPE_CHECKING:
    from orange_core.literature.service import LiteratureService

__all__ = [
    "DEFAULT_QUERY_TERMS",
    "FIELD_WEIGHTS",
    "GENERIC_TERMS",
    "METERED_DEPTH",
    "METERED_SOURCES",
    "RRF_K",
    "NoveltyCandidates",
    "QuerySet",
    "broaden_query",
    "build_queries",
    "cheap_novelty_candidates",
    "key_terms",
    "normalize_query",
    "query_signature",
    "us_spelling",
]

#: Key terms per query (3–5 work well with all-terms-required search engines).
DEFAULT_QUERY_TERMS = 4
#: How much an occurrence in each card field counts towards a term's score.
FIELD_WEIGHTS: Mapping[str, float] = {
    "keywords": 3.0,
    "title": 3.0,
    "method": 2.0,
    "claimed_delta": 2.0,
    "problem": 1.0,
    "extra": 1.0,
}
"""The problem statement mostly names the context, shared by most of the field's literature; title,
method and claimed delta name the idea itself."""
#: Factor applied to a term's score for every earlier query that used it (diminishing returns).
REUSE_PENALTY = 0.5
#: Number words: a compound with one ("two-stage", "three-way") is spelled many ways in the literature.
_NUMBER_WORDS = frozenset("one two three four five six seven eight nine ten single dual double triple".split())
#: The most frequent verbs of general English (base forms; inflections are added by
#: :func:`_verb_forms`). Topic words are nouns and their modifiers; these verbs name none.
_COMMON_VERBS = (
    "be have do say get make go know take see come think look want give use find tell ask work seem feel "
    "try leave call need become keep let begin help show hold bring happen provide include continue set "
    "change lead understand follow stop create allow add spend grow offer remember consider appear wait "
    "serve send expect build stay fall reach remain suggest raise pass require report decide return "
    "explain hope develop carry receive agree produce choose involve increase reduce describe apply move "
    "turn put mean"
).split()
_IRREGULAR_FORMS = (
    "was were been being had did done said got gotten made went gone knew known took taken saw seen came "
    "thought gave given found told felt left became kept began begun held brought set led understood "
    "spent grew grown fell fallen meant put ran"
).split()


def _verb_forms(base: str) -> list[str]:
    """``base`` with its regular ``-s`` / ``-ed`` / ``-ing`` forms (``keep`` → ``keeps``, ``keeped``,
    ``keeping``: a non-word form is harmless)."""
    if base.endswith("e"):
        return [base, base + "s", base + "d", base[:-1] + "ing"]
    if base.endswith("y") and len(base) > 2 and base[-2] not in "aeiou":
        return [base, base[:-1] + "ies", base[:-1] + "ied", base + "ing"]
    return [base, base + "s", base + "ed", base + "ing", base + base[-1] + "ing", base + base[-1] + "ed"]


#: Generic research vocabulary, by category (compared after
#: :func:`~orange_core.literature._text.light_stem`). Chosen only when nothing more specific is left.
GENERIC_TERMS: frozenset[str] = frozenset(
    light_stem(w)
    for w in [*(f for v in _COMMON_VERBS for f in _verb_forms(v)), *_IRREGULAR_FORMS, *(
        # what research works with and produces
        "model models modeling method methods methodology technique techniques algorithm algorithms "
        "architecture architectures design system systems data dataset datasets task tasks problem problems "
        "experiment experiments experimental setting settings setup scenario scenarios case cases "
        "example examples application applications solution solutions strategy strategies scheme schemes "
        "procedure procedures process processes component components module modules variant variants "
        "version versions alternative alternatives baseline baselines benchmark benchmarks result results "
        "outcome outcomes finding findings evidence hypothesis claim claims analysis analyses "
        # doing research
        "train trains trained training test tests tested testing evaluate evaluates evaluated evaluating "
        "evaluation evaluations compare compares compared comparing comparison comparisons measure "
        "measures measured measuring analyze analyzes analyzed analyse analysed apply applies applied "
        "implement implements implemented implementation perform performs performed achieve achieves "
        "achieved obtain obtains obtained provide provides provided require requires required allow "
        "allows enable enables increase increases increased reduce reduces reduced outperform outperforms "
        "learn learns learned learning run runs build builds add adds compute computes computed "
        # evaluation and quantity
        "performance accuracy accurate quality cost costs costly expensive cheap efficiency effect effects "
        "impact error errors rate rates amount number numbers size sizes level levels range value values "
        "factor factors degree time times step steps stage stages part parts set sets type types kind "
        "form point points "
        # comparison, scope and time
        "large larger largest small smaller smallest high higher highest low lower lowest long longer "
        "short shorter fast faster slow slower early earlier late later old new recent current existing "
        "prior previous original final standard conventional typical general generic common simple "
        "strong weak main key important specific particular similar same other overall whole full "
        "entire multiple several many each instead versus against within without less more most least few "
        "usually often typically widely commonly "
        # number words
        "one two three four five six seven eight nine ten first second third"
    ).split()]
)
#: Services that charge per search (OpenAlex keyless: 1000 credits / day, 10 per search).
METERED_SOURCES: frozenset[str] = frozenset({"openalex"})
#: A metered search costs the same for 5 or 15 results: metered sources return this many times
#: ``per_query`` works.
METERED_DEPTH = 3
#: Rank constant of reciprocal rank fusion — the standard value (Cormack, Clarke & Büttcher, SIGIR
#: 2009), not tuned on Orange's eval sets.
RRF_K = 60
#: A bare quantity: a number with an optional magnitude or ratio suffix, a range, or a number joined to
#: a magnitude word (``12k``, ``3.5b``, ``10x``, ``40%``, ``1990-2010``, ``7-billion-parameter``) —
#: rarely written the same way twice. Not technical tokens that start with a digit (``3d``, ``5g``,
#: ``1-bit``).
_QUANTITY_RE = re.compile(
    r"^\d[\d.,]*(?:[kmbt]|bn|x|%)?(?:-\d[\d.,]*(?:[kmbt]|bn|x|%)?)*"
    r"(?:-(?:thousand|million|billion|trillion)(?:-[a-z]+)?)?$"
)


class QuerySet(BaseModel):
    """Ordered, de-duplicated keyword queries (most useful first; within a query, strongest term first)."""

    queries: list[str] = Field(default_factory=list)

    def __iter__(self) -> Iterator[str]:  # type: ignore[override]
        return iter(self.queries)

    def __len__(self) -> int:
        return len(self.queries)


# --------------------------------------------------------------------------------------------
# key terms
# --------------------------------------------------------------------------------------------


@dataclass
class _Term:
    text: str
    stem: str
    first: int
    fields: dict[str, int] = field(default_factory=dict)
    """field → position of the first occurrence in that field."""

    @property
    def specificity(self) -> float:
        if _QUANTITY_RE.match(self.text):
            return 0.15  # bare quantities
        if self.stem in GENERIC_TERMS:
            return 0.3
        parts = [p for p in self.text.split("-") if p]
        if len(parts) < 2:
            return 1.0
        if all(light_stem(p) in GENERIC_TERMS for p in parts):
            return 0.5  # a compound of generic words ("large-scale", "high-quality")
        if any(p in _NUMBER_WORDS or not p.isalpha() for p in parts):
            return 0.75  # a compound with a number or symbol is spelled many ways
        return 1.0

    def score(self, weights: Mapping[str, float]) -> float:
        """Specificity × the weights of the fields the term occurs in — all of them for a specific term
        (an idea's core recurs in title, method and problem), only the best one for a generic or
        numeric term (that it recurs says nothing)."""
        field_weights = [weights.get(f, 1.0) for f in self.fields]
        spread = sum(field_weights) if self.specificity >= 1.0 else max(field_weights, default=0.0)
        return self.specificity * spread


def _field_terms(fields: Mapping[str, str | Sequence[str] | None]) -> dict[str, list[_Term]]:
    """Terms of every field (``extract_keywords`` of the text), merged across fields by stem."""
    by_stem: dict[str, _Term] = {}
    per_field: dict[str, list[_Term]] = {}
    order = 0
    for name, value in fields.items():
        texts = [value] if isinstance(value, str) else list(value or [])
        terms: list[_Term] = []
        pos = 0
        for text in texts:
            for raw in extract_keywords(normalize_query(text or "", max_chars=2000), max_terms=60):
                word = us_spelling(raw)
                stem = light_stem(word)
                term = by_stem.get(stem)
                if term is None:
                    term = by_stem[stem] = _Term(text=word, stem=stem, first=order)
                    order += 1
                if name not in term.fields:
                    term.fields[name] = pos
                    terms.append(term)
                pos += 1
        if terms:
            per_field[name] = terms
    return per_field


def _ranked(terms: Sequence[_Term], weights: Mapping[str, float], field_name: str | None = None) -> list[_Term]:
    """Best first: score, then earlier in the field (or the card), then first seen."""
    return sorted(
        terms,
        key=lambda t: (-t.score(weights), t.fields.get(field_name, 0) if field_name else t.first, t.first),
    )


def key_terms(text: str, *, max_terms: int = DEFAULT_QUERY_TERMS) -> list[str]:
    """The ``max_terms`` most specific keywords of one text (generic words and quantities last)."""
    terms = _field_terms({"extra": text}).get("extra", [])
    return [t.text for t in _ranked(terms, FIELD_WEIGHTS, "extra")[:max_terms]]


def broaden_query(query: str) -> str | None:
    """The query without its last (weakest) term; ``None`` when fewer than two terms would remain."""
    terms = query.split()
    return " ".join(terms[:-1]) if len(terms) > 2 else None


# --------------------------------------------------------------------------------------------
# queries
# --------------------------------------------------------------------------------------------


def query_signature(query: str) -> frozenset[str]:
    """The word set of a query (case, order and plurals ignored): a query whose signature is contained in
    an earlier one's adds nothing an all-terms-required search engine would not find for the earlier
    query or its broadening."""
    return frozenset(light_stem(w) for w in query.casefold().split())


_signature = query_signature


def build_queries(
    *,
    title: str | None = None,
    keywords: Sequence[str] = (),
    problem: str | None = None,
    method: str | None = None,
    claimed_delta: str | None = None,
    extra: Sequence[str] = (),
    max_queries: int = 6,
    max_terms: int = DEFAULT_QUERY_TERMS,
) -> QuerySet:
    """Short, diverse keyword queries for an idea card (module docstring).

    In order: the explicit ``keywords`` (as given), the title's key terms, method × problem (the
    strongest method terms with the strongest problem terms), the card's central terms (all fields), the
    method's, the problem's and the claimed delta's key terms, then each ``extra`` phrase (reduced to its
    key terms). Each query keeps the best term of its field and then prefers terms that no earlier query
    used (:data:`REUSE_PENALTY`), so the queries differ. Every query has at most ``max_terms`` terms,
    strongest first, so dropping the last term broadens it (:func:`broaden_query`). A query whose word
    set (order, case and plurals ignored) equals or is contained in an earlier one is dropped."""
    max_terms = max(1, int(max_terms))
    kws = [normalize_query(k) for k in keywords if k and normalize_query(k)]
    fields: dict[str, str | Sequence[str] | None] = {
        "title": title,
        "keywords": kws,
        "problem": problem,
        "method": method,
        "claimed_delta": claimed_delta,
    }
    per_field = _field_terms(fields)
    everything = list({t.stem: t for terms in per_field.values() for t in terms}.values())
    used: Counter[str] = Counter()

    def pick(pool: Sequence[_Term], n: int, name: str | None) -> list[_Term]:
        """The best term of ``pool`` (the query's topic anchor), then the best by score discounted by
        :data:`REUSE_PENALTY` for every earlier query that used the term: each query looks at the idea
        from another side without drifting off its topic."""
        ranked = _ranked(pool, FIELD_WEIGHTS, name)  # stable: ties keep the field's order
        if not ranked:
            return []
        rest = sorted(ranked[1:], key=lambda t: -(t.score(FIELD_WEIGHTS) * REUSE_PENALTY ** used[t.stem]))
        return _ranked([ranked[0], *rest[: n - 1]], FIELD_WEIGHTS, name)

    def method_x_problem() -> list[_Term]:
        method_terms = pick(per_field.get("method", []), max(1, max_terms // 2), "method")
        taken = {t.stem for t in method_terms}
        problem_pool = [t for t in per_field.get("problem", []) if t.stem not in taken]
        problem_terms = pick(problem_pool, max_terms - len(method_terms), "problem")
        if not (method_terms and problem_terms):
            return []
        return _ranked([*method_terms, *problem_terms], FIELD_WEIGHTS)

    # Built one after the other: each candidate discounts the terms of the queries kept before it.
    candidates: list[Callable[[], list[_Term]]] = []
    if kws:
        # explicit keywords were chosen by the user / the explorer: kept in their order
        candidates.append(lambda: per_field.get("keywords", [])[:max_terms])
    candidates.append(lambda: pick(per_field.get("title", []), max_terms, "title"))
    candidates.append(method_x_problem)
    candidates.append(lambda: pick(everything, max_terms, None))
    for name in ("method", "problem", "claimed_delta"):
        candidates.append(lambda name=name: pick(per_field.get(name, []), max_terms, name))  # type: ignore[misc]

    out: list[str] = []
    signatures: list[frozenset[str]] = []

    def add(words: Sequence[str]) -> bool:
        query = " ".join(words)
        sig = _signature(query)
        if not query or len(out) >= max_queries:
            return False
        # the same words, or a subset of an earlier query (its broadening finds those anyway)
        if any(sig <= s for s in signatures):
            return False
        out.append(query)
        signatures.append(sig)
        return True

    for build in candidates:
        terms = build()
        if add([t.text for t in terms]):
            used.update(t.stem for t in terms)
    for phrase in extra:
        if phrase:
            add(key_terms(phrase, max_terms=max_terms))
    return QuerySet(queries=out)


# --------------------------------------------------------------------------------------------
# retrieval
# --------------------------------------------------------------------------------------------


class NoveltyCandidates(BaseModel):
    """Fused top results of a :class:`QuerySet` (closest existing works first)."""

    works: list[Work] = Field(default_factory=list)
    hits: dict[str, list[str]] = Field(default_factory=dict)
    """Work key → the queries whose results contained it."""
    scores: dict[str, float] = Field(default_factory=dict)
    """Work key → fused score (reciprocal rank fusion over every (query, source) answer)."""
    outgoing_queries: list[str] = Field(default_factory=list)
    """Exactly what was sent (after the privacy reduction), one per query that left the machine —
    including queries whose services all failed afterwards and broadened retries — for the provenance
    log."""
    sent: dict[str, str] = Field(default_factory=dict)
    """Query → what was sent for it (its privacy-reduced form), for the queries of the call that left
    the machine — without the broadened retries (what a later lookup may reuse as the work's queries)."""
    errors: dict[str, str] = Field(default_factory=dict)
    """Query → error code for queries that failed completely (a failed broadened retry is listed under
    the broadened query, see ``broadened``)."""
    broadened: dict[str, str] = Field(default_factory=dict)
    """Query → the broader query sent to the sources that found nothing for it."""


def _keyword_sources(service: Any, sources: Sequence[str] | None) -> list[str] | None:
    if sources is not None:
        return list(sources)
    names = getattr(service, "keyword_sources", None)
    return list(names) if isinstance(names, list | tuple) else None


async def cheap_novelty_candidates(
    service: LiteratureService,
    query_set: QuerySet | Sequence[str],
    *,
    per_query: int = 10,
    limit: int = 30,
    sources: Sequence[str] | None = None,
    year_from: int | None = None,
    broaden: bool = True,
    metered_searches: int | None = 2,
    rank_constant: float | None = None,
    first_answers_first: bool = True,
) -> NoveltyCandidates:
    """Run every query (each source returns up to ``per_query`` works, metered ones
    :data:`METERED_DEPTH` times as many), merge duplicates across queries and sources, and rank by
    reciprocal rank fusion: ``Σ 1 / (k + rank + 1)`` over every (query, source) answer that contains the
    work (``k = rank_constant``, default :data:`RRF_K`; every source weighted alike). Works that are the
    first answer of at least one (query, source) list come first (in fused order), then the rest
    (``first_answers_first=False``: plain RRF order); ties are broken by the number of queries that
    found the work, then citations, then first appearance.

    ``broaden``: a source that answered a query with nothing gets the query without its weakest term
    (:func:`broaden_query`) once. ``metered_searches``: at most this many searches of the call go to
    each of :data:`METERED_SOURCES` (``None``: no limit), the first queries first. A failing query is
    recorded in ``errors`` and does not stop the others."""
    queries = list(query_set.queries if isinstance(query_set, QuerySet) else query_set)
    per_query = max(1, int(per_query))
    k = float(rank_constant) if rank_constant is not None else float(RRF_K)
    available = _keyword_sources(service, sources)
    metered_used: dict[str, int] = {}
    collected: list[Work] = []
    contributions: list[float] = []
    first_answers: list[bool] = []
    found_by: list[str] = []
    result = NoveltyCandidates()

    def allowed(names: Sequence[str] | None) -> list[str] | None:
        if names is None or metered_searches is None:
            return list(names) if names is not None else None
        return [n for n in names if n not in METERED_SOURCES or metered_used.get(n, 0) < metered_searches]

    def spend(names: list[str] | None) -> None:
        for n in names or ():
            if n in METERED_SOURCES:
                metered_used[n] = metered_used.get(n, 0) + 1

    def depth(names: list[str] | None) -> int | dict[str, int]:
        if names is None:
            return per_query
        return {n: per_query * (METERED_DEPTH if n in METERED_SOURCES else 1) for n in names}

    async def run(query: str, names: list[str] | None, label: str, *, retry: bool = False) -> Any:
        """Send ``query`` to ``names``; hits are credited to ``label`` (the original query), errors are
        recorded under ``query`` itself."""
        limits = depth(names)
        total = sum(limits.values()) if isinstance(limits, dict) else per_query * 4
        try:
            res = await service.search(
                query,
                limit=max(1, total),
                per_source_limit=limits,
                sources=names,
                year_from=year_from,
            )
        except (InvalidQuery, PrivacyRestricted) as exc:  # refused before anything was sent
            result.errors.setdefault(query, exc.code)
            return None
        except LiteratureError as exc:  # every source failed — after the query was sent
            spend(names)
            result.errors.setdefault(query, exc.code)
            sent = exc.details.get("outgoing_query") or service.outgoing_query(query)
            if sent:
                result.outgoing_queries.append(str(sent))
                if not retry:
                    result.sent.setdefault(label, str(sent))
            return None
        spend(names)
        result.outgoing_queries.append(res.outgoing_query)
        if not retry:
            result.sent.setdefault(label, res.outgoing_query)
        ranks: Mapping[str, Mapping[str, int]] = getattr(res, "ranks", None) or {}
        for i, work in enumerate(res.works):
            per_source = ranks.get(work.key) or {s: i for s in work.sources_seen[:1]} or {"": i}
            contributions.append(sum(1.0 / (k + r + 1) for r in per_source.values()))
            first_answers.append(any(r == 0 for r in per_source.values()))
            collected.append(work)
            found_by.append(label)
        return res

    for query in queries:
        names = allowed(available)
        if names is not None and not names:
            continue
        res = await run(query, names, query)
        if res is None or not broaden:
            continue
        empty = [
            r.source
            for r in getattr(res, "requests", [])
            if not r.error and r.count == 0 and (names is None or r.source in names)
        ]
        wider = broaden_query(res.outgoing_query)
        retry = allowed(empty)
        if empty and wider and retry:
            result.broadened[query] = wider
            await run(wider, retry, query, retry=True)

    ranked: list[tuple[bool, float, int, int, int, Work, list[str]]] = []
    for order, group in enumerate(group_duplicates(collected)):
        work = merge_works([collected[i] for i in group])
        queries_hit = list(dict.fromkeys(found_by[i] for i in group))
        score = sum(contributions[i] for i in group)
        first = first_answers_first and any(first_answers[i] for i in group)
        ranked.append((not first, -score, -len(queries_hit), -(work.cited_by or 0), order, work, queries_hit))
    ranked.sort(key=lambda r: r[:5])
    for _, neg_score, _, _, _, work, queries_hit in ranked[: max(0, limit)]:
        result.works.append(work)
        result.hits[work.key] = queries_hit
        result.scores[work.key] = round(-neg_score, 6)
    return result
