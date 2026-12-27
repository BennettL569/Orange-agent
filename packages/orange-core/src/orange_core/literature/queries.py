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

**Novelty lookups** (``docs/dev/NOVELTY-RETRIEVAL.md``) add three stages: an **any-term query**
(:func:`any_query`: the card's strongest terms among those the normal queries send, answered by works
containing *any* of them, relevance order — the cure for an all-terms-required engine that finds nothing
because the paper says one term differently), the **citation-graph neighbours** of the first hits
(OpenAlex ids only, :meth:`LiteratureService.citation_neighbours`), and a **local ordering** of the
whole pool by its BM25 match with the full card (:mod:`~orange_core.literature.rerank`, on this
machine): the searches gather candidates, the card orders them. A record without an abstract cannot be
judged that way; it keeps its retrieval place when its title alone contains every key term of a query
(a precise title match), and otherwise follows the readable works.

Privacy: every query is built by :func:`~orange_core.literature.keywords.extract_keywords` — only
keywords of the card leave the machine — and :meth:`LiteratureService.search` reduces them again in
``keywords_only`` mode. British spellings are sent in their American form
(:func:`~orange_core.literature._text.us_spelling`), the one exception to "every sent term is a
substring of the input". What a lookup exposes: :func:`build_queries` sends at most ``max_queries`` ×
``max_terms`` distinct terms (6 × 4 in the verify pipeline) chosen to be the idea's most specific
words, from the title, the problem, the method **and the claimed delta**; a broadened retry sends a
subset of a query already sent, never a new term; the any-term query sends terms those queries send
anyway; the citation stage sends public work identifiers (``W…`` ids, DOIs, arXiv ids) of retrieved
works. The full card text is sent only with ``external_search = "full"`` (one OpenAlex semantic
search).

**Retrieval language** (plan §5.13, :mod:`orange_core.literature.language`): with ``language="en"``
(the derived retrieval language of the built-in sources) terms containing CJK characters are left
out of every query — the international databases index mostly English text — while English
technical terms inside Chinese text are kept. If that leaves no query at all, the builder falls back
to all terms (logged at info level): a search never runs with nothing. ``language=None`` keeps every
term (the behaviour of runs recorded before the retrieval language existed).

The pipeline calls these inside ``ctx.step`` (HTTP is a side effect); results are Pydantic models, so
``model_dump(mode="json")`` makes them step-serialisable.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Awaitable, Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from orange_core.i18n import normalize_locale
from orange_core.literature._text import CJK_CLASS, light_stem, us_spelling
from orange_core.literature.errors import InvalidQuery, LiteratureError, PrivacyRestricted
from orange_core.literature.keywords import extract_keywords, normalize_query
from orange_core.literature.matching import group_duplicates
from orange_core.literature.model import Work, merge_works
from orange_core.literature.rerank import has_abstract, permute_by_text, title_covers

if TYPE_CHECKING:
    from orange_core.literature.service import LiteratureService

__all__ = [
    "ANY_DEPTH",
    "ANY_QUERY_TERMS",
    "CITATION_SEEDS",
    "DEFAULT_QUERY_TERMS",
    "FIELD_WEIGHTS",
    "GENERIC_TERMS",
    "METERED_DEPTH",
    "METERED_MAX_WORKS",
    "METERED_SOURCES",
    "RRF_K",
    "SEED_SCAN",
    "NoveltyCandidates",
    "QuerySet",
    "any_query",
    "broaden_query",
    "build_queries",
    "cheap_novelty_candidates",
    "contains_cjk",
    "key_terms",
    "mainly_cjk",
    "normalize_query",
    "query_signature",
    "us_spelling",
]

log = logging.getLogger(__name__)

#: Key terms per query (3–5 work well with all-terms-required search engines).
DEFAULT_QUERY_TERMS = 4
#: Terms of the any-term query (:func:`any_query`); ``keywords_only`` sends at most 12 terms anyway.
ANY_QUERY_TERMS = 10
#: Works per source of an any-term search: a relevance-ranked list, read deeper (same price per request).
ANY_DEPTH = 50
#: Works of the first ranking whose citation-graph neighbours are added (``citations=True``).
CITATION_SEEDS = 5
#: With a ``seed_filter``, at most ``SEED_SCAN × citation_seeds`` works of the ranking are offered to it.
SEED_SCAN = 3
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
#: A metered search costs the same for 5 or 30 results: metered sources return this many times
#: ``per_query`` works, up to :data:`METERED_MAX_WORKS`.
METERED_DEPTH = 3
#: Works a metered keyword search returns at most (an any-term search reads ``any_depth``): a longer
#: list makes a bigger answer, not a cheaper one.
METERED_MAX_WORKS = 30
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
#: A term containing CJK characters (Han, kana, Hangul): left out with ``language="en"``.
_CJK_TERM_RE = re.compile(f"[{CJK_CLASS}]")


def _drops_cjk(language: str | None) -> bool:
    return language is not None and normalize_locale(language) == "en"


def contains_cjk(text: str) -> bool:
    """True when ``text`` contains CJK characters (Han, kana, Hangul) — the retrieval-language check
    for queries already written (a point's own queries, a scout output)."""
    return bool(_CJK_TERM_RE.search(text))


def mainly_cjk(text: str, share: float = 0.2) -> bool:
    """True when at least ``share`` of the letters of ``text`` are CJK: a text written in Chinese, Japanese
    or Korean, whatever English names it contains (one CJK character says about as much as a few letters)."""
    letters = [c for c in text if c.isalpha()]
    return bool(letters) and sum(1 for c in letters if contains_cjk(c)) >= share * len(letters)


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


def _field_terms(
    fields: Mapping[str, str | Sequence[str] | None], *, language: str | None = None
) -> dict[str, list[_Term]]:
    """Terms of every field (``extract_keywords`` of the text), merged across fields by stem.
    ``language="en"``: terms containing CJK characters are left out (the retrieval language)."""
    drop_cjk = _drops_cjk(language)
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
                if drop_cjk and _CJK_TERM_RE.search(word):
                    continue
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


def key_terms(text: str, *, max_terms: int = DEFAULT_QUERY_TERMS, language: str | None = None) -> list[str]:
    """The ``max_terms`` most specific keywords of one text (generic words and quantities last).
    ``language="en"``: CJK terms are left out (the retrieval language)."""
    terms = _field_terms({"extra": text}, language=language).get("extra", [])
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
    language: str | None = None,
) -> QuerySet:
    """Short, diverse keyword queries for an idea card (module docstring).

    In order: the explicit ``keywords`` (as given), the title's key terms, method × problem (the
    strongest method terms with the strongest problem terms), the card's central terms (all fields), the
    method's, the problem's and the claimed delta's key terms, then each ``extra`` phrase (reduced to its
    key terms). Each query keeps the best term of its field and then prefers terms that no earlier query
    used (:data:`REUSE_PENALTY`), so the queries differ. Every query has at most ``max_terms`` terms,
    strongest first, so dropping the last term broadens it (:func:`broaden_query`). A query whose word
    set (order, case and plurals ignored) equals or is contained in an earlier one is dropped.

    ``language``: the retrieval language (plan §5.13). ``"en"`` leaves CJK terms out of every query
    (card fields and explicit keywords); English technical terms inside Chinese text are kept. When
    nothing remains, all terms are used instead (logged): a search never runs with nothing.
    ``None``: every term (today's behaviour)."""
    max_terms = max(1, int(max_terms))
    kws = [normalize_query(k) for k in keywords if k and normalize_query(k)]
    fields: dict[str, str | Sequence[str] | None] = {
        "title": title,
        "keywords": kws,
        "problem": problem,
        "method": method,
        "claimed_delta": claimed_delta,
    }
    per_field = _field_terms(fields, language=language)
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
            add(key_terms(phrase, max_terms=max_terms, language=language))
    if not out and _drops_cjk(language):
        log.info("no %s terms in the card; searching with all terms instead", language)
        return build_queries(
            title=title,
            keywords=keywords,
            problem=problem,
            method=method,
            claimed_delta=claimed_delta,
            extra=extra,
            max_queries=max_queries,
            max_terms=max_terms,
        )
    return QuerySet(queries=out)


def any_query(
    sent: Sequence[str],
    *,
    title: str | None = None,
    keywords: Sequence[str] = (),
    problem: str | None = None,
    method: str | None = None,
    claimed_delta: str | None = None,
    max_terms: int = ANY_QUERY_TERMS,
) -> str | None:
    """One any-term query of the card's strongest terms (best first), chosen **only among the words
    of the queries in** ``sent`` — the any-term search exposes no keyword the normal queries do not
    send already. ``None`` when fewer than three such terms exist.

    All-terms-required engines answer the short queries with nothing when the idea's paper uses other
    words for one of the terms; an any-term search ranks works by how many (and how rare) of the terms
    they share instead (OpenAlex and arXiv rank by relevance, Crossref always does)."""
    allowed = {light_stem(w) for q in sent for w in q.casefold().split()}
    fields: dict[str, str | Sequence[str] | None] = {
        "title": title,
        "keywords": [normalize_query(k) for k in keywords if k],
        "problem": problem,
        "method": method,
        "claimed_delta": claimed_delta,
    }
    per_field = _field_terms(fields)
    everything = list({t.stem: t for terms in per_field.values() for t in terms}.values())
    chosen = [t.text for t in _ranked(everything, FIELD_WEIGHTS) if t.stem in allowed][: max(1, max_terms)]
    return " ".join(chosen) if len(chosen) >= 3 else None


# --------------------------------------------------------------------------------------------
# retrieval
# --------------------------------------------------------------------------------------------


class NoveltyCandidates(BaseModel):
    """Fused top results of a :class:`QuerySet` (closest existing works first)."""

    works: list[Work] = Field(default_factory=list)
    hits: dict[str, list[str]] = Field(default_factory=dict)
    """Work key → the queries whose results contained it."""
    scores: dict[str, float] = Field(default_factory=dict)
    """Work key → retrieval score (reciprocal rank fusion over every (query, source) answer and citation
    list). With the local re-ranking (``idea``) the order of ``works`` follows the match with the card,
    not this score."""
    outgoing_queries: list[str] = Field(default_factory=list)
    """Exactly what was sent (after the privacy reduction), one per query that left the machine —
    including queries whose services all failed afterwards and broadened retries — for the provenance
    log."""
    sent: dict[str, str] = Field(default_factory=dict)
    """Query → what was sent for it (its privacy-reduced form), for the normal (all-terms) queries of the
    call that left the machine — what a later lookup may reuse as the work's own search queries. Not the
    broadened retries, not the any-term queries (``any_queries``) and not the semantic search's text
    (``semantic_query``): a later lookup would send those again as all-terms keyword queries."""
    semantic_query: str | None = None
    """What the semantic search sent (``external_search = "full"`` only), when it left the machine."""
    errors: dict[str, str] = Field(default_factory=dict)
    """Query → error code for queries that failed completely (a failed broadened retry is listed under
    the broadened query, see ``broadened``)."""
    broadened: dict[str, str] = Field(default_factory=dict)
    """Query → the broader query sent to the sources that found nothing for it."""
    any_queries: list[str] = Field(default_factory=list)
    """The any-term queries that were sent (``match="any"``)."""
    citation_lookups: list[str] = Field(default_factory=list)
    """Citation-graph lookups as sent (``openalex:<what>``, identifiers only)."""
    answered: int = 0
    """Searches of the call that at least one source answered (with works or with none): ``0`` with
    ``errors`` set means no search got an answer (every source failed, or every query was refused)."""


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
    any_queries: Sequence[str] = (),
    any_depth: int = ANY_DEPTH,
    idea: Mapping[str, Any] | None = None,
    citations: bool = False,
    citation_seeds: int = CITATION_SEEDS,
    seed_filter: Callable[[Work], Awaitable[bool]] | None = None,
    semantic_text: str | None = None,
) -> NoveltyCandidates:
    """Run every query (each source returns up to ``per_query`` works, metered ones
    :data:`METERED_DEPTH` times as many, at most :data:`METERED_MAX_WORKS`), merge duplicates across queries and sources, and rank by
    reciprocal rank fusion: ``Σ 1 / (k + rank + 1)`` over every (query, source) answer that contains the
    work (``k = rank_constant``, default :data:`RRF_K`; every source weighted alike). Works that are the
    first answer of at least one (query, source) list of a normal (all-terms) query come first (in fused
    order), then the rest (``first_answers_first=False``: plain RRF order); ties are broken by the number
    of queries that found the work, then citations, then first appearance. Any-term, semantic and
    citation lists are fused like the others but give no first place: they are wide lists that add
    candidates.

    ``semantic_text`` (only with ``external_search = "full"``; the service refuses it otherwise): one
    OpenAlex semantic search of that text first, ``any_depth`` works, on top of the metered searches.
    ``any_queries`` are sent next, as any-term searches (``match="any"``: the services rank works
    sharing more of the terms first) with ``any_depth`` works per source; they take the first metered
    searches. ``broaden``: a source that answered a (normal) query with nothing gets the query without
    its weakest term (:func:`broaden_query`) once. ``metered_searches``: at most this many searches of
    the call go to each of :data:`METERED_SOURCES` (``None``: no limit), the first queries first. A
    failing query is recorded in ``errors`` and does not stop the others.

    ``citations``: the first ``citation_seeds`` works of that ranking are expanded through OpenAlex's
    citation graph (:meth:`LiteratureService.citation_neighbours`, identifiers only); each neighbour list
    is fused like one more answer list. ``seed_filter`` (an eval that simulates an earlier date): only
    works it accepts become seeds, the first ``citation_seeds`` of at most :data:`SEED_SCAN` ×
    ``citation_seeds`` works offered in ranking order. ``idea`` (the card's fields): the merged pool is then ordered on
    this machine by its match with the whole card (:func:`~orange_core.literature.rerank.permute_by_text`:
    BM25 over title and abstract, the abstract read through its term profile, which a recorded eval
    fixture stores in place of the text) — the searches only gather candidates, they saw a few keywords;
    a work whose record has no abstract keeps its retrieval place when its title contains every key term
    of one of ``query_set``'s queries (:func:`~orange_core.literature.rerank.title_covers`), the others
    follow the readable works in retrieval order. ``scores`` stay the retrieval scores. Citations are expanded from the
    re-ranked order (``seed_filter``: only from works it accepts)."""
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

    def depth(names: list[str] | None, base: int) -> int | dict[str, int]:
        if names is None:
            return base
        metered = max(base, min(per_query * METERED_DEPTH, METERED_MAX_WORKS))
        return {n: metered if n in METERED_SOURCES else base for n in names}

    def take(works: Sequence[Work], label: str, ranks_of: Any, *, first: bool) -> None:
        for i, work in enumerate(works):
            per_source = ranks_of(work, i)
            contributions.append(sum(1.0 / (k + r + 1) for r in per_source.values()))
            first_answers.append(first and any(r == 0 for r in per_source.values()))
            collected.append(work)
            found_by.append(label)

    def note_sent(sent: str, label: str, match: str, retry: bool) -> None:
        result.outgoing_queries.append(sent)
        if match == "semantic":
            result.semantic_query = result.semantic_query or sent
        elif match == "all" and not retry:
            result.sent.setdefault(label, sent)

    async def run(
        query: str, names: list[str] | None, label: str, *, retry: bool = False, match: str = "all"
    ) -> Any:
        """Send ``query`` to ``names``; hits are credited to ``label`` (the original query), errors are
        recorded under ``query`` itself (a semantic search's under ``"semantic"``)."""
        err_key = "semantic" if match == "semantic" else query
        limits = depth(names, any_depth if match in ("any", "semantic") else per_query)
        total = sum(limits.values()) if isinstance(limits, dict) else limits * 4
        kwargs: dict[str, Any] = {"match": "any"} if match == "any" else {}
        if match == "semantic":
            kwargs = {"semantic": True}
            limits = total = min(any_depth, 50)
        try:
            res = await service.search(
                query,
                limit=max(1, total),
                per_source_limit=limits,
                sources=names,
                year_from=year_from,
                **kwargs,
            )
        except (InvalidQuery, PrivacyRestricted) as exc:  # refused before anything was sent
            result.errors.setdefault(err_key, exc.code)
            return None
        except LiteratureError as exc:  # every source failed — after the query was sent
            if match != "semantic":
                spend(names)
            result.errors.setdefault(err_key, exc.code)
            sent = exc.details.get("outgoing_query") or service.outgoing_query(query)
            if sent:
                note_sent(str(sent), label, match, retry)
            return None
        if match != "semantic":
            spend(names)
        result.answered += 1
        note_sent(res.outgoing_query, label, match, retry)
        ranks: Mapping[str, Mapping[str, int]] = getattr(res, "ranks", None) or {}
        take(
            res.works,
            label,
            lambda w, i: ranks.get(w.key) or {s: i for s in w.sources_seen[:1]} or {"": i},
            # a first answer is a precise match only when every term was required: the deep any-term
            # and semantic lists add candidates (fused like any list), not first places
            first=match == "all",
        )
        return res

    if semantic_text and semantic_text.strip():
        await run(semantic_text, ["openalex"], "semantic", match="semantic")
    for query in any_queries:
        names = allowed(available)
        if names is not None and not names:
            continue
        if await run(query, names, query, match="any") is not None:
            result.any_queries.append(query)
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

    ranked = _fuse(collected, contributions, first_answers, found_by, first_answers_first, idea, k, queries)
    if citations and ranked:
        seeds = await _citation_seeds([r[0] for r in ranked], citation_seeds, seed_filter)
        neighbours = await _citation_neighbours(service, seeds)
        if neighbours is not None:
            result.citation_lookups = [
                f"{q.source}:{q.query}" + (f" ({q.error})" if q.error else "") for q in neighbours.requests
            ]
            for nl in neighbours.lists:
                take(nl.works, f"citations:{nl.kind}", lambda w, i: {"openalex": i}, first=False)
            ranked = _fuse(collected, contributions, first_answers, found_by, first_answers_first, idea, k, queries)
    for work, score, queries_hit in ranked[: max(0, limit)]:
        result.works.append(work)
        result.hits[work.key] = queries_hit
        result.scores[work.key] = round(score, 6)
    return result


async def _citation_seeds(
    ranked: list[Work], n: int, seed_filter: Callable[[Work], Awaitable[bool]] | None
) -> list[Work]:
    if seed_filter is None:
        return ranked[: max(0, n)]
    seeds: list[Work] = []
    for work in ranked[: max(0, n) * SEED_SCAN]:
        if len(seeds) >= n:
            break
        if await seed_filter(work):
            seeds.append(work)
    return seeds


async def _citation_neighbours(service: Any, seeds: list[Work]) -> Any:
    expand = getattr(service, "citation_neighbours", None)
    if not callable(expand) or not seeds:
        return None
    try:
        return await expand(seeds)
    except LiteratureError as exc:  # the citation graph only adds candidates
        log.info("citation expansion failed: %s", exc.code)
        return None


def _fuse(
    collected: Sequence[Work],
    contributions: Sequence[float],
    first_answers: Sequence[bool],
    found_by: Sequence[str],
    first_answers_first: bool,
    idea: Mapping[str, Any] | None,
    k: float,
    queries: Sequence[str] = (),
) -> list[tuple[Work, float, list[str]]]:
    """Merged works best first, with their final score and the labels of the lists that found them
    (see :func:`cheap_novelty_candidates`; ``queries``: the normal all-terms queries, whose precise title
    matches keep their retrieval place when they have no abstract)."""
    ranked: list[tuple[bool, float, int, int, int, Work, list[str]]] = []
    for order, group in enumerate(group_duplicates(list(collected))):
        work = merge_works([collected[i] for i in group])
        queries_hit = list(dict.fromkeys(found_by[i] for i in group))
        score = sum(contributions[i] for i in group)
        first = first_answers_first and any(first_answers[i] for i in group)
        ranked.append((not first, -score, -len(queries_hit), -(work.cited_by or 0), order, work, queries_hit))
    ranked.sort(key=lambda r: r[:5])
    if not idea:
        return [(r[5], -r[1], r[6]) for r in ranked]
    # two stages: the searches gathered the candidates, the match with the whole card orders them
    works = [r[5] for r in ranked]
    keep = [
        pos
        for pos, work in enumerate(works)
        if not has_abstract(work) and any(title_covers(work.title, q) for q in queries)
    ]
    text_positions = permute_by_text(works, idea, keep_place=keep)
    order = sorted(range(len(ranked)), key=lambda pos: (text_positions[pos], pos))
    return [(ranked[pos][5], -ranked[pos][1], ranked[pos][6]) for pos in order]
