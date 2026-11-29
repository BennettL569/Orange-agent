"""Does a sanitised fixture replay the live ranking? (``docs/dev/NOVELTY-RETRIEVAL.md`` §8)

A raw recording (``sanitize=False``, abstracts kept, outside the repository) replays exactly what the
live run saw, so its replay *is* the live ranking. :func:`compare` sanitises it the way a committed
fixture is sanitised — abstracts replaced by their profiles over the items' card terms
(:class:`~orange_evals.httpfixtures.ProfileSpec`), contact data removed — and runs the verify
pipeline's lookup (:func:`orange_evals.adapters.verify_literature`, the code path of the pipeline and
the evals) of every item on both, comparing the whole ranked pool and the requests sent. With
``profiles=False`` the sanitised copy drops the abstracts instead (the rules before abstract profiles),
for comparison.

Used by ``evals/replay_equivalence.py`` (the recorded runs) and ``tests/test_replay_check.py`` (an
invented corpus).
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from orange_evals import adapters
from orange_evals.httpfixtures import FixtureStore, ProfileSpec
from orange_evals.literature import Privacy, fixture_path, open_literature

__all__ = ["ItemComparison", "compare", "sanitized_copy"]

#: Depth of the compared ranking: the whole merged pool (the pipeline shows the first
#: :data:`adapters.VERIFY_WORKS`; everything after the cut is compared too).
POOL_LIMIT = 1000


@dataclass
class ItemComparison:
    id: str
    live: list[str]
    """Work keys of the live ranking (replay of the raw recording), best first."""
    replay: list[str]
    """Work keys of the sanitised replay."""
    live_requests: list[str]
    replay_requests: list[str]
    live_rank: int | None = None
    replay_rank: int | None = None
    """1-based rank of the item's source paper (when ``is_source`` is given)."""
    replay_misses: list[str] = field(default_factory=list)

    @property
    def same_ranking(self) -> bool:
        return self.live == self.replay

    @property
    def same_requests(self) -> bool:
        return self.live_requests == self.replay_requests

    @property
    def first_difference(self) -> int | None:
        """0-based position of the first differing work (``None``: identical)."""
        for i, (a, b) in enumerate(zip(self.live, self.replay, strict=False)):
            if a != b:
                return i
        return None if len(self.live) == len(self.replay) else min(len(self.live), len(self.replay))

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "same_ranking": self.same_ranking,
            "same_requests": self.same_requests,
            "first_difference": self.first_difference,
            "pool": len(self.live),
            "live_rank": self.live_rank,
            "replay_rank": self.replay_rank,
            "replay_misses": len(self.replay_misses),
        }


def sanitized_copy(raw: FixtureStore, path: Path, vocabulary: frozenset[str] | None) -> FixtureStore:
    """``raw`` sanitised like a committed fixture: abstracts become profiles over ``vocabulary``
    (``None``: abstracts dropped)."""
    spec = ProfileSpec.new(vocabulary) if vocabulary else None
    return raw.sanitized(path, note="sanitised copy for the replay check", profiles=spec)


async def _rank(
    fixtures: Path,
    name: str,
    privacy: Privacy,
    sources: Sequence[str] | None,
    card: dict[str, Any],
    scratch: Path,
) -> tuple[list[Any], list[str], list[str]]:
    lit = open_literature(name, "replay", scratch=scratch, fixtures_dir=fixtures, privacy=privacy,
                          sources=list(sources) if sources else None)
    try:
        found = await adapters.verify_literature(lit.service, dict(card), limit=POOL_LIMIT,
                                                 per_query=adapters.CARD_PER_QUERY)
        transport = lit.transport
        sent = list(getattr(transport, "served", [])) + [f"MISS {m}" for m in lit.misses]
        return list(found.works), sent, list(lit.misses)
    finally:
        await lit.aclose()


async def compare(
    raw: FixtureStore,
    name: str,
    items: Sequence[dict[str, Any]],
    *,
    privacy: Privacy = "keywords_only",
    sources: Sequence[str] | None = None,
    profiles: bool = True,
    is_source: Callable[[Any, dict[str, Any]], bool] | None = None,
    workdir: Path | None = None,
) -> list[ItemComparison]:
    """Replay every item (``{"id", "card", …}``) on ``raw`` (the live ranking) and on its sanitised copy
    (:func:`sanitized_copy`; the vocabulary is the items' card terms) and compare (see the module
    docstring). ``name`` / ``privacy``: the fixture file name the replays use."""
    base = Path(workdir or tempfile.mkdtemp(prefix="orange-replay-check-"))
    clean_dir = base / "sanitised"
    if raw.path.exists() and raw.path == fixture_path(name, privacy, raw.path.parent):
        live_dir = raw.path.parent  # replay the raw recording in place
    else:
        live_dir = base / "live"
        raw_copy = FixtureStore(path=fixture_path(name, privacy, live_dir), header=dict(raw.header))
        raw_copy.merge(raw.exchanges.values())
        raw_copy.save()
    vocabulary = (
        frozenset().union(*(adapters.idea_vocabulary(dict(it["card"])) for it in items)) if profiles else None
    )
    sanitized_copy(raw, fixture_path(name, privacy, clean_dir), vocabulary).save()
    out: list[ItemComparison] = []
    for n, item in enumerate(items):
        live, live_sent, _ = await _rank(live_dir, name, privacy, sources, item["card"], base / f"s{n}a")
        replay, replay_sent, misses = await _rank(clean_dir, name, privacy, sources, item["card"], base / f"s{n}b")

        def rank(works: list[Any], item: dict[str, Any] = item) -> int | None:
            if is_source is None:
                return None
            return next((i for i, w in enumerate(works, 1) if is_source(w, item)), None)

        out.append(
            ItemComparison(
                id=str(item["id"]),
                live=[w.key for w in live],
                replay=[w.key for w in replay],
                live_requests=live_sent,
                replay_requests=replay_sent,
                live_rank=rank(live),
                replay_rank=rank(replay),
                replay_misses=misses,
            )
        )
    return out
