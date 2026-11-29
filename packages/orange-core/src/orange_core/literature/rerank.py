"""Local re-ranking of retrieved works against the full idea text (plan §5.5 novelty check).

The literature services only ever see a few keywords of an idea (``keywords_only``), so their relevance
order reflects those keywords alone. This module ranks the merged pool **on this machine** against the
whole card — title, problem, hypothesis, method, claimed delta — with Okapi BM25 (Robertson &
Zaragoza 2009, the standard ``k1 = 1.2``, ``b = 0.75``; nothing here is tuned on Orange's eval sets).
Nothing is sent anywhere: it reads the metadata the services already returned.

* **Documents**: a work's title (counted twice, as a title says more about a paper than one sentence
  of its abstract), its abstract when the response carried one, and its topics. Recorded eval fixtures
  carry no abstracts (``evals/README.md``), so an offline replay ranks on titles and topics only.
* **Terms**: lower-cased words with English stop words and generic academic filler removed, British
  spellings in American form, regular plurals folded (:func:`~orange_core.literature._text.light_stem`),
  hyphenated compounds split (``long-context`` meets ``long context``), plus every pair of adjacent
  terms (``sparse attention``) — phrases separate a method from a mere co-occurrence of its words.
* **Query weights**: a card term counts with the weight of every field it occurs in
  (:data:`FIELD_WEIGHTS`: title, method and claimed delta name the idea; problem and hypothesis add
  context), so the idea's core vocabulary, which recurs across fields, weighs most. Generic research
  vocabulary (:data:`~orange_core.literature.queries.GENERIC_TERMS`) counts a third.
* **IDF** comes from the pool itself (``log(1 + (N - n + 0.5) / (n + 0.5))``): words that every
  retrieved work shares (the topic words of the search) separate nothing, the idea's distinctive
  words do.

CJK text is compared character bigram by bigram (no segmenter ships with Orange).

**Works without an abstract** (:func:`has_abstract`: about a third of a live pool, e.g. Crossref-only
records and publishers whose abstracts OpenAlex does not carry) cannot be judged against the card. A
title-only score does not place them fairly either: the any-word services (Crossref) return exactly the
records whose *titles* repeat the query words, often figure captions, reviews and other fields, so their
titles outscore the readable works' titles (measured on the 2026-11-29 recordings,
``docs/dev/NOVELTY-RETRIEVAL.md`` §3). :func:`permute_by_text` therefore keeps such a work in its
*retrieval* place when its title alone contains every key term of one of the all-terms queries
(:func:`title_covers`: the precision an all-terms engine requires, checked on this machine) — an exact
or near-exact title match stays where plain fusion put it — and puts the others after the readable
works, in retrieval order.
"""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from itertools import pairwise
from typing import Any

from orange_core.literature._text import CJK_CLASS, LATIN_EXT_CLASS, light_stem, us_spelling
from orange_core.literature.keywords import ACADEMIC_FILLER, ENGLISH_STOP_WORDS
from orange_core.literature.model import Work

__all__ = [
    "BM25_B",
    "BM25_K1",
    "FIELD_WEIGHTS",
    "MIN_ABSTRACT_WORDS",
    "MIN_COVER_TERMS",
    "TITLE_REPEAT",
    "has_abstract",
    "idea_terms",
    "permute_by_text",
    "rerank",
    "score_works",
    "title_covers",
    "work_terms",
]

BM25_K1 = 1.2
BM25_B = 0.75
#: Weight of a card field's terms in the query (cf. :data:`orange_core.literature.queries.FIELD_WEIGHTS`,
#: which picks the keywords that are sent; the hypothesis is only read here, on this machine).
FIELD_WEIGHTS: Mapping[str, float] = {
    "title": 3.0,
    "method": 2.0,
    "claimed_delta": 2.0,
    "keywords": 2.0,
    "problem": 1.0,
    "hypothesis": 1.0,
}
#: How many times a work's title counts in its document (a simplified BM25F field weight).
TITLE_REPEAT = 2
#: Weight factor of generic research vocabulary in the query.
GENERIC_FACTOR = 1.0 / 3.0

_WORD_RE = re.compile(f"[0-9A-Za-z{LATIN_EXT_CLASS}]+(?:['’][a-z]+)?|[{CJK_CLASS}]+")
_CJK_RE = re.compile(f"^[{CJK_CLASS}]+$")
_SKIP = ENGLISH_STOP_WORDS | ACADEMIC_FILLER


def _generic_terms() -> frozenset[str]:
    from orange_core.literature.queries import GENERIC_TERMS  # queries imports this module's users

    return GENERIC_TERMS


def _terms(text: str) -> list[str]:
    """Unigrams of ``text`` in order (see the module docstring); CJK runs become character bigrams."""
    out: list[str] = []
    for m in _WORD_RE.finditer(unicodedata.normalize("NFKC", text or "").lower()):
        token = m.group(0)
        if _CJK_RE.match(token):
            out.extend(token[i : i + 2] for i in range(max(1, len(token) - 1)) if len(token) >= 2)
            continue
        token = token.split("'")[0].split("’")[0]
        if len(token) < 2 or token in _SKIP or (token.isdigit() and len(token) < 4):
            continue
        out.append(light_stem(us_spelling(token)))
    return out


def _with_bigrams(unigrams: Sequence[str]) -> list[str]:
    return [*unigrams, *(f"{a} {b}" for a, b in pairwise(unigrams))]


def work_terms(work: Work) -> list[str]:
    """The document of one work: title (×:data:`TITLE_REPEAT`), abstract and topics, as terms."""
    parts = [work.title or ""] * TITLE_REPEAT + [work.abstract or "", *(work.topics or [])]
    terms: list[str] = []
    for part in parts:
        terms.extend(_with_bigrams(_terms(part)))
    return terms


def idea_terms(idea: Mapping[str, Any]) -> dict[str, float]:
    """Query term → weight for a card (``title``, ``problem``, ``hypothesis``, ``method``,
    ``claimed_delta``, ``keywords``); fields not listed in :data:`FIELD_WEIGHTS` count 1."""
    generic = _generic_terms()
    weights: dict[str, float] = {}
    for name, value in idea.items():
        texts = [value] if isinstance(value, str) else [str(v) for v in (value or []) if v]
        field_weight = FIELD_WEIGHTS.get(name, 1.0)
        seen: set[str] = set()
        for text in texts:
            seen.update(_with_bigrams(_terms(text)))
        for term in seen:
            parts = term.split(" ")
            factor = GENERIC_FACTOR if all(p in generic for p in parts) else 1.0
            weights[term] = weights.get(term, 0.0) + field_weight * factor
    return weights


def score_works(works: Sequence[Work], idea: Mapping[str, Any]) -> list[float]:
    """BM25 score of every work against the card (same order as ``works``); 0.0 for an empty card."""
    query = idea_terms(idea)
    if not works or not query:
        return [0.0] * len(works)
    docs = [Counter(work_terms(w)) for w in works]
    lengths = [sum(d.values()) for d in docs]
    avg = (sum(lengths) / len(lengths)) or 1.0
    n_docs = len(docs)
    df: Counter[str] = Counter()
    for d in docs:
        df.update(t for t in d if t in query)
    idf = {t: math.log(1.0 + (n_docs - n + 0.5) / (n + 0.5)) for t, n in df.items()}
    scores: list[float] = []
    for d, length in zip(docs, lengths, strict=True):
        norm = BM25_K1 * (1.0 - BM25_B + BM25_B * length / avg)
        score = 0.0
        for term, tf in d.items():
            weight = query.get(term)
            if weight:
                score += weight * idf[term] * tf * (BM25_K1 + 1.0) / (tf + norm)
        scores.append(score)
    return scores


def rerank(works: Sequence[Work], idea: Mapping[str, Any]) -> list[int]:
    """Indices of ``works`` from the best local match to the worst (ties keep the input order)."""
    scores = score_works(works, idea)
    return sorted(range(len(works)), key=lambda i: (-scores[i], i))


#: An abstract shorter than this many words does not make a work re-rankable (a stub says too little).
MIN_ABSTRACT_WORDS = 20


def has_abstract(work: Work) -> bool:
    """The record carries an abstract the local ranking can read (:data:`MIN_ABSTRACT_WORDS`)."""
    return len((work.abstract or "").split()) >= MIN_ABSTRACT_WORDS


#: An all-terms query needs at least this many key terms before a title that contains them all counts
#: as a precise match (two common words in a title say little).
MIN_COVER_TERMS = 3
_TITLE_WORD_RE = re.compile(f"[0-9a-z{LATIN_EXT_CLASS}]+(?:-[0-9a-z{LATIN_EXT_CLASS}]+)*")


def _cover_stem(word: str) -> str:
    return light_stem(us_spelling(word))


def _title_stems(title: str) -> set[str]:
    out: set[str] = set()
    for m in _TITLE_WORD_RE.finditer(unicodedata.normalize("NFKC", title or "").casefold()):
        word = m.group(0)
        out.add(_cover_stem(word))
        if "-" in word:
            out.update(_cover_stem(part) for part in word.split("-") if part)
    return out


def _query_terms(query: str) -> list[str]:
    terms = []
    for m in _TITLE_WORD_RE.finditer(unicodedata.normalize("NFKC", query or "").casefold()):
        word = m.group(0)
        if len(word) >= 2 and word not in _SKIP:
            terms.append(word)
    return list(dict.fromkeys(terms))


def title_covers(title: str, query: str) -> bool:
    """Does ``title`` contain every key term of the keyword query ``query`` (at least
    :data:`MIN_COVER_TERMS` of them; stop words and generic filler ignored, plurals and British
    spellings folded, a hyphenated term also matched by its parts)?"""
    terms = _query_terms(query)
    if len(terms) < MIN_COVER_TERMS:
        return False
    have = _title_stems(title)
    return all(
        _cover_stem(t) in have or ("-" in t and all(_cover_stem(p) in have for p in t.split("-") if p))
        for t in terms
    )


def permute_by_text(
    works: Sequence[Work], idea: Mapping[str, Any], *, keep_place: Collection[int] = ()
) -> list[int]:
    """The local text order of ``works`` (given in retrieval order), as the position of each work in it:
    the works whose record has an abstract (:func:`has_abstract`), best BM25 match with the card first;
    the works without one whose index is in ``keep_place`` (the caller's precise title matches,
    :func:`title_covers`) at their retrieval index among them (an exact-title match answered first stays
    first); then the other works without one, in retrieval order — a record that carries only a title
    cannot be judged against the card (and the cut-off text of a recorded fixture, which has no
    abstracts, leaves the retrieval order exactly as it is)."""
    readable = [i for i, w in enumerate(works) if has_abstract(w)]
    if not readable or not idea:
        return list(range(len(works)))
    scores = score_works([works[i] for i in readable], idea)
    text_order = [readable[j] for j in sorted(range(len(readable)), key=lambda j: (-scores[j], j))]
    anchored = sorted(i for i in set(keep_place) if 0 <= i < len(works) and not has_abstract(works[i]))
    order: list[int] = []
    next_anchor = 0
    for i in text_order:
        while next_anchor < len(anchored) and anchored[next_anchor] <= len(order):
            order.append(anchored[next_anchor])
            next_anchor += 1
        order.append(i)
    order += anchored[next_anchor:]
    taken = set(order)
    order += [i for i in range(len(works)) if i not in taken]
    positions = [0] * len(works)
    for pos, i in enumerate(order):
        positions[i] = pos
    return positions

