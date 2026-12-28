"""Embedding similarity between a research point and a venue's recently accepted papers (plan §5.4 item 2.1:
"对比研究点和近期录用论文的嵌入，再加上 LLM 给出的理由").

The number is one half of the scope match (:func:`orange_core.venues.assess.assess_point_detailed` averages it
with the scope judge's fit) and is shown to the judge and in the judgment record.

**Reference works.** The venue's recent works: its OpenAlex source (the profile's ``openalex_id``, else an ISSN
lookup — never a fuzzy name search), one list call for the 50 most-cited works of the last three years that have
an abstract (:func:`~orange_core.venues.openalex_data.recent_works`, 1 credit). Without a known source the
profile's ``exemplars`` (DOIs) are used instead (``basis = "exemplars"``). Only these public identifiers leave the
machine; the point's text goes to the routed ``embedder`` model only (like the knowledge base, plan §D8).

**Calibration** (model-agnostic: raw cosine values differ a lot between embedding models). With ``n`` reference
works and ``k = min(5, n - 1)``:

* ``raw`` — the mean of the point's ``k`` highest cosine similarities to the works;
* ``reference`` — the median, over the works, of each work's mean ``k`` highest cosine similarities to the
  *other* works (how close the venue's papers are to each other);
* ``value = clamp(raw / reference, 0, 1)``: 1.0 means "as close to the venue's papers as they are to each other".

**Graceful skip.** :func:`venue_scope_similarity` returns ``None`` (logged at info level) when no
embedder is routed (checked first: then no request is made at all), in demo mode, when OpenAlex is not enabled
for the project, when the profile has neither an OpenAlex source nor exemplars, with fewer than
:data:`MIN_WORKS` reference works, and on literature or embedder errors (offline cache misses included). The
assessment then runs on the judge's fit alone, as before.

Remote embedding calls use the workspace's :class:`~orange_core.budget.RequestMeter`, with the attribution
of the surrounding assessment step. Unknown prices skip this optional similarity everywhere. Budget exhaustion
skips it outside a durable job and propagates inside one so the job pauses.
"""

from __future__ import annotations

import hashlib
import logging
import math
import statistics
import threading
from collections import OrderedDict
from collections.abc import Sequence
from datetime import date
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, Field

from orange_core.budget.meter import in_durable_job
from orange_core.errors import BudgetExceeded
from orange_core.literature.sources.openalex import work_from_openalex

if TYPE_CHECKING:
    from orange_core.literature.service import LiteratureService
    from orange_core.runtime_api import Embedder
    from orange_core.venues.schema import VenueProfile

__all__ = [
    "MIN_WORKS",
    "ScopeSimilarity",
    "calibrate",
    "clear_vector_cache",
    "cosine",
    "point_text",
    "venue_scope_similarity",
]

log = logging.getLogger(__name__)

#: Fewer reference works than this give no similarity (the median would be noise).
MIN_WORKS = 5
#: Neighbours averaged per vector.
TOP_K = 5
POINT_TEXT_CHARS = 4000
WORK_TEXT_CHARS = 2000
EMBED_BATCH = 16
CACHE_SIZE = 4096


class ScopeSimilarity(BaseModel):
    """The calibrated similarity of a point to a venue's recent papers, with what it was computed from."""

    value: float = Field(ge=0, le=1)
    """Calibrated 0–1 value (1 = as close as the venue's papers are to each other)."""
    raw: float
    """Mean of the point's top-k cosine similarities to the works."""
    reference: float
    """Median top-k cosine similarity among the works themselves."""
    works: int = Field(ge=0)
    model: str
    basis: Literal["recent", "exemplars"] = "recent"
    source: str | None = None
    window_from: date | None = None
    window_to: date | None = None

    def window_label(self) -> str:
        """``2023-12-04..2026-12-04`` for recent works, ``exemplars`` for the exemplar fallback."""
        if self.basis == "exemplars" or self.window_from is None or self.window_to is None:
            return "exemplars"
        return f"{self.window_from.isoformat()}..{self.window_to.isoformat()}"


# --- maths ----------------------------------------------------------------------------------------


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosine similarity (0.0 for a zero vector or vectors of different length)."""
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def _top_mean(values: Sequence[float], k: int) -> float:
    top = sorted(values, reverse=True)[: max(1, k)]
    return sum(top) / len(top)


def calibrate(point: Sequence[float], works: Sequence[Sequence[float]]) -> tuple[float | None, float, float]:
    """``(value, raw, reference)`` for a point vector against the works' vectors (module docstring).
    ``value`` is ``None`` with fewer than two works or a non-positive reference."""
    n = len(works)
    if n < 2:
        return None, 0.0, 0.0
    k = min(TOP_K, n - 1)
    raw = _top_mean([cosine(point, w) for w in works], k)
    per_work = []
    for i, wi in enumerate(works):
        per_work.append(_top_mean([cosine(wi, wj) for j, wj in enumerate(works) if j != i], k))
    reference = statistics.median(per_work)
    if not math.isfinite(raw) or not math.isfinite(reference) or reference <= 0:
        return None, raw, reference
    value = max(0.0, min(1.0, raw / reference))
    return round(value, 3), round(raw, 4), round(reference, 4)


# --- texts ----------------------------------------------------------------------------------------


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit]


def point_text(point_like: Any) -> str:
    """The point's own words: title, problem, hypothesis, method and claimed increment (≤ 4000 chars)."""

    def get(name: str) -> Any:
        if isinstance(point_like, dict):
            return point_like.get(name)
        return getattr(point_like, name, None)

    parts = [
        get("title"),
        get("problem"),
        get("hypothesis"),
        get("method"),
        get("claimed_increment") or get("claimed_delta"),
    ]
    return _clip("\n".join(str(p) for p in parts if p), POINT_TEXT_CHARS)


def _work_text(title: str | None, abstract: str | None) -> str:
    return _clip("\n".join(p for p in (title or "", abstract or "") if p), WORK_TEXT_CHARS)


# --- vector cache ---------------------------------------------------------------------------------


class _VectorCache:
    """Bounded LRU of vectors keyed by ``(model id, dimensions, sha256(kind + text))`` (thread-safe), so the
    same venue's works are not embedded again for every point."""

    def __init__(self, size: int = CACHE_SIZE) -> None:
        self.size = size
        self._data: OrderedDict[tuple[str, int, str], list[float]] = OrderedDict()
        self._lock = threading.Lock()

    @staticmethod
    def key(embedder: Embedder, kind: str, text: str) -> tuple[str, int, str]:
        digest = hashlib.sha256(f"{kind}\n{text}".encode()).hexdigest()
        return (str(getattr(embedder, "model_id", "")), int(getattr(embedder, "dimensions", 0) or 0), digest)

    def get(self, key: tuple[str, int, str]) -> list[float] | None:
        with self._lock:
            vec = self._data.get(key)
            if vec is not None:
                self._data.move_to_end(key)
            return vec

    def put(self, key: tuple[str, int, str], vec: list[float]) -> None:
        with self._lock:
            self._data[key] = vec
            self._data.move_to_end(key)
            while len(self._data) > self.size:
                self._data.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)


_CACHE = _VectorCache()


def clear_vector_cache() -> None:
    """Forget every cached vector (tests)."""
    _CACHE.clear()


async def _embed(embedder: Embedder, texts: list[str], *, kind: str = "document") -> list[list[float]]:
    out: list[list[float] | None] = [None] * len(texts)
    missing: list[int] = []
    for i, text in enumerate(texts):
        vec = _CACHE.get(_VectorCache.key(embedder, kind, text))
        if vec is None:
            missing.append(i)
        else:
            out[i] = vec
    for start in range(0, len(missing), EMBED_BATCH):
        chunk = missing[start : start + EMBED_BATCH]
        vectors = await embedder.embed([texts[i] for i in chunk], kind=kind)
        if len(vectors) != len(chunk):
            raise ValueError(f"the embedder returned {len(vectors)} vectors for {len(chunk)} texts")
        for i, vec in zip(chunk, vectors, strict=True):
            values = [float(x) for x in vec]
            out[i] = values
            _CACHE.put(_VectorCache.key(embedder, kind, texts[i]), values)
    return [v if v is not None else [] for v in out]


# --- the similarity -------------------------------------------------------------------------------


async def _reference_texts(
    profile: VenueProfile, literature: LiteratureService, today: date
) -> tuple[list[str], Literal["recent", "exemplars"], str | None, date | None, date | None]:
    from orange_core.venues.openalex_data import recent_works, recent_works_filters, resolve_source_id

    source_id = await resolve_source_id(literature, profile)
    if source_id is not None:
        rows = await recent_works(literature, source_id, today)
        texts = []
        for row in rows:
            work = work_from_openalex(row)
            if work is None or not work.abstract:
                continue
            texts.append(_work_text(work.title, work.abstract))
        filters = recent_works_filters(today)
        window_from = date.fromisoformat(filters["from_publication_date"])
        return texts, "recent", source_id, window_from, today
    if profile.exemplars:
        works = await literature.works_by_doi(profile.exemplars)
        texts = [_work_text(w.title, w.abstract) for w in works if (w.title or w.abstract)]
        return texts, "exemplars", None, None, None
    return [], "recent", None, None, None


async def venue_scope_similarity(
    profile: VenueProfile,
    point_like: Any,
    *,
    literature: LiteratureService | None,
    embedder: Embedder | None,
    today: date,
    demo: bool = False,
) -> ScopeSimilarity | None:
    """The calibrated similarity, or ``None`` after an optional failure; job budget errors propagate."""
    if embedder is None:
        return None  # checked first: no embedder → no request at all
    if demo or literature is None:
        return None
    try:
        if literature.source("openalex") is None:
            return None
        if not profile.openalex_id and not profile.issn and not profile.eissn and not profile.exemplars:
            return None
        text = point_text(point_like)
        if not text:
            return None
        works, basis, source_id, window_from, window_to = await _reference_texts(profile, literature, today)
        works = list(dict.fromkeys(w for w in works if w))
        if len(works) < MIN_WORKS:
            log.info("scope similarity for %s skipped: %d reference works", profile.id, len(works))
            return None
        vectors = await _embed(embedder, [text, *works])
        if any(not v for v in vectors):
            return None
        value, raw, reference = calibrate(vectors[0], vectors[1:])
        if value is None:
            return None
        return ScopeSimilarity(
            value=value,
            raw=raw,
            reference=reference,
            works=len(works),
            model=str(getattr(embedder, "model_id", "") or "embedder"),
            basis=basis,
            source=source_id,
            window_from=window_from,
            window_to=window_to,
        )
    except Exception as exc:
        if isinstance(exc, BudgetExceeded) and in_durable_job():
            raise
        log.info("scope similarity for %s skipped: %s", profile.id, type(exc).__name__)
        return None
