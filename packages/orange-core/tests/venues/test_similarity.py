"""Scope similarity to a venue's recently accepted papers (plan §5.4 item 2.1)."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest
from orange_core.kb.testing import HashEmbedder
from orange_core.literature.errors import OfflineCacheMiss
from orange_core.literature.model import Work, WorkIds
from orange_core.shared_types import VerdictScope
from orange_core.venues.loader import VenueRegistry
from orange_core.venues.record_text import similarity_line
from orange_core.venues.similarity import (
    ScopeSimilarity,
    _VectorCache,
    calibrate,
    clear_vector_cache,
    cosine,
    point_text,
    venue_scope_similarity,
)

TODAY = date(2026, 12, 4)
POINT = {
    "title": "Neural operator surrogates for turbulent channel flow",
    "problem": "Direct numerical simulation of turbulent flow is expensive.",
    "hypothesis": "A Fourier neural operator trained on coarse DNS predicts wall shear stress within 5 percent.",
    "method": "Train a neural operator on channel flow snapshots and compare with large eddy simulation.",
    "claimed_increment": "Cheaper surrogate with error bounds.",
}
ABSTRACTS = [
    "We present a discontinuous Galerkin scheme for compressible turbulent flow with shock capturing.",
    "A neural operator learns the solution map of the Navier-Stokes equations for turbulent channel flow.",
    "Physics-informed neural networks approximate solutions of partial differential equations in fluid dynamics.",
    "A lattice Boltzmann method simulates multiphase flow in porous media with high accuracy.",
    "We study reduced order models for turbulent flows using proper orthogonal decomposition and neural networks.",
    "An implicit time integration scheme for stiff kinetic equations in plasma physics.",
]


def _row(i: int, abstract: str) -> dict[str, Any]:
    words = abstract.split()
    return {
        "id": f"https://openalex.org/W{i}",
        "doi": f"https://doi.org/10.1016/j.jcp.2024.{i}",
        "title": " ".join(words[:6]),
        "abstract_inverted_index": {w: [k] for k, w in enumerate(words)},
        "cited_by_count": 100 - i,
    }


class FakeLit:
    def __init__(
        self,
        *,
        enabled: bool = True,
        rows: list[dict[str, Any]] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.enabled = enabled
        self.rows = [_row(i, a) for i, a in enumerate(ABSTRACTS)] if rows is None else rows
        self.error = error
        self.calls: list[str] = []

    def source(self, name: str) -> object | None:
        self.calls.append("source")
        return object() if self.enabled else None

    async def venue_source(self, query: str) -> tuple[dict[str, Any] | None, None]:
        self.calls.append(f"venue_source:{query}")
        if self.error:
            raise self.error
        return {"id": "https://openalex.org/S148709879"}, None

    async def source_works(
        self, sid: str, *, filters: Any = None, limit: int = 50, sort: Any = None
    ) -> list[dict[str, Any]]:
        self.calls.append(f"source_works:{sid}:{(filters or {}).get('from_publication_date')}")
        if self.error:
            raise self.error
        return list(self.rows)

    async def works_by_doi(self, dois: list[str]) -> list[Work]:
        self.calls.append(f"works_by_doi:{len(dois)}")
        return [
            Work(ids=WorkIds(doi=d), title=f"Paper {k}", abstract=ABSTRACTS[k % len(ABSTRACTS)])
            for k, d in enumerate(dois)
        ]


class BrokenEmbedder(HashEmbedder):
    async def embed(self, texts: list[str], *, kind: str = "document") -> list[list[float]]:
        raise RuntimeError("provider down")


@pytest.fixture(autouse=True)
def _fresh_cache() -> None:
    clear_vector_cache()


def _jcp() -> Any:
    return VenueRegistry().get("venue/jcp")


def test_calibration_maths() -> None:
    works = [[1.0, 0.0], [0.9, 0.1], [0.8, 0.2]]
    value, raw, reference = calibrate([1.0, 0.0], works)
    assert value == 1.0 and raw >= reference  # as close as the papers are to each other, capped at 1
    value, raw, _ = calibrate([0.0, 1.0], works)
    assert value is not None and value < 0.5 and raw < 0.3
    assert calibrate([1.0, 0.0], [[1.0, 0.0]]) == (None, 0.0, 0.0)  # one work: no reference
    assert calibrate([1.0, 0.0], [[1.0, 0.0], [-1.0, 0.0]])[0] is None  # non-positive reference
    assert cosine([0.0, 0.0], [1.0, 0.0]) == 0.0 and cosine([1.0], [1.0, 2.0]) == 0.0


def test_point_text_uses_the_points_own_words() -> None:
    text = point_text(POINT)
    assert "Neural operator surrogates" in text and "Cheaper surrogate" in text
    assert len(point_text({"title": "x" * 10_000})) == 4000


async def test_similarity_from_recent_works() -> None:
    lit, emb = FakeLit(), HashEmbedder()
    sim = await venue_scope_similarity(_jcp(), POINT, literature=lit, embedder=emb, today=TODAY)  # type: ignore[arg-type]
    assert isinstance(sim, ScopeSimilarity)
    assert 0 <= sim.value <= 1 and sim.works == 6 and sim.basis == "recent" and sim.source == "S148709879"
    assert sim.model == emb.model_id and sim.window_label() == "2023-12-04..2026-12-04"
    assert "source_works:S148709879:2023-12-04" in lit.calls
    assert all(kind == "document" for kind, _ in emb.calls)
    # the venue's works are cached: a second point embeds only its own text
    emb.calls.clear()
    await venue_scope_similarity(
        _jcp(), {**POINT, "title": "Another idea"}, literature=lit, embedder=emb, today=TODAY
    )  # type: ignore[arg-type]
    assert emb.calls == [("document", 1)]


async def test_exemplars_when_no_source_is_known() -> None:
    iclr = VenueRegistry().get("venue/iclr")
    profile = iclr.model_copy(update={"exemplars": [f"10.1234/x{k}" for k in range(5)]})
    lit = FakeLit()
    sim = await venue_scope_similarity(profile, POINT, literature=lit, embedder=HashEmbedder(), today=TODAY)  # type: ignore[arg-type]
    assert (
        sim is not None and sim.basis == "exemplars" and sim.works == 5 and sim.window_label() == "exemplars"
    )
    assert "works_by_doi:5" in lit.calls and not any(c.startswith("venue_source") for c in lit.calls)


async def test_no_embedder_makes_no_request() -> None:
    lit = FakeLit()
    assert await venue_scope_similarity(_jcp(), POINT, literature=lit, embedder=None, today=TODAY) is None  # type: ignore[arg-type]
    assert lit.calls == []


@pytest.mark.parametrize(
    ("lit", "embedder", "demo", "profile"),
    [
        (FakeLit(), HashEmbedder(), True, "venue/jcp"),  # demo mode
        (FakeLit(enabled=False), HashEmbedder(), False, "venue/jcp"),  # OpenAlex not enabled
        (FakeLit(), HashEmbedder(), False, "venue/iclr"),  # no source, no exemplars
        (
            FakeLit(rows=[_row(i, a) for i, a in enumerate(ABSTRACTS[:4])]),
            HashEmbedder(),
            False,
            "venue/jcp",
        ),  # < 5
        (FakeLit(error=OfflineCacheMiss("offline", details={})), HashEmbedder(), False, "venue/jcp"),
        (FakeLit(), BrokenEmbedder(), False, "venue/jcp"),
    ],
)
async def test_graceful_none(lit: FakeLit, embedder: Any, demo: bool, profile: str) -> None:
    got = await venue_scope_similarity(
        VenueRegistry().get(profile),
        POINT,
        literature=lit,
        embedder=embedder,
        today=TODAY,
        demo=demo,  # type: ignore[arg-type]
    )
    assert got is None


def test_vector_cache_is_bounded() -> None:
    cache = _VectorCache(size=2)
    emb = HashEmbedder()
    for text in ("a", "b", "c"):
        cache.put(_VectorCache.key(emb, "document", text), [1.0])
    assert len(cache) == 2 and cache.get(_VectorCache.key(emb, "document", "a")) is None
    other = HashEmbedder(model_id="test:other")
    assert _VectorCache.key(emb, "document", "b") != _VectorCache.key(other, "document", "b")


def test_record_line_shows_the_basis() -> None:
    scope = VerdictScope(fit=4, verdict="in_scope", similarity=0.82)
    assert similarity_line(scope, "en") == "Similarity to recently accepted papers: 0.82"
    full = scope.model_copy(
        update={
            "similarity_works": 40,
            "similarity_model": "openai:emb",
            "similarity_window": "2023-12-04..2026-12-04",
        }
    )
    line = similarity_line(full, "en")
    assert (
        "40 recently accepted papers" in line and "2023-12-04 – 2026-12-04" in line and "openai:emb" in line
    )
    assert "40" in similarity_line(full, "zh-CN")
    ex = full.model_copy(update={"similarity_window": "exemplars"})
    assert "exemplar" in similarity_line(ex, "en")
