"""No leakage: the novelty runners' retrieval sees only the idea card.

The gold fields of a novelty item (``source``, ``source_ids``, ``source_title``, ``source_year``,
``source_venue``, ``note``) exist only to *recognise* the source paper among the results. Nothing of
them may reach a query, a request or the ranking. Checked as an invariance: every item of both sets is
retrieved twice from the same in-memory corpus (which holds the source paper), once as written and
once with every gold field replaced by a canary; the requests sent and the ranked works must be
identical, and no canary may appear in any request."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from orange_core.literature import Work, WorkIds
from orange_core.literature.testing import FakeLiteratureService
from orange_evals.datasets import load_set
from orange_evals.runners import novelty

CANARY_TITLE = "Zqxv canary title nobody would ever search"
CANARY_ID = "arxiv:2999.99999"
CANARY_DOI = "doi:10.99999/canary.leak"


def _corpus(items: list[Any]) -> list[Work]:
    """Every source paper (under its real title and ids) plus a few distractors."""
    works = []
    for n, item in enumerate(items):
        ids: dict[str, str] = {}
        for key in item.source_ids:
            scheme, _, value = key.partition(":")
            ids.setdefault(scheme, value)
        works.append(
            Work(
                ids=WorkIds(**ids),
                title=item.source_title,
                year=item.source_year,
                abstract=" ".join([item.idea.problem, item.idea.method]),
                sources_seen=["openalex" if n % 2 else "arxiv"],
                cited_by=100 + n,
            )
        )
    for n, word in enumerate(["attention", "diffusion", "weather", "operator", "materials", "reasoning"]):
        works.append(
            Work(
                ids=WorkIds(doi=f"10.1000/distractor.{n}"),
                title=f"A study of {word} models",
                year=2020,
                abstract=f"We study {word} at scale with standard baselines and many experiments.",
                sources_seen=["crossref"],
            )
        )
    return works


def _canary(item: Any) -> Any:
    return item.model_copy(
        update={
            "source": CANARY_ID,
            "source_ids": [CANARY_ID, CANARY_DOI],
            "source_title": CANARY_TITLE,
            "source_year": 1901,
            "source_venue": "Canary Venue",
            "note": CANARY_TITLE,
        }
    )


async def _retrieve(items: list[Any], corpus: list[Work], item: Any) -> tuple[list[str], list[str]]:
    service = FakeLiteratureService(corpus)
    lit = SimpleNamespace(service=service)
    got = await novelty.retrieve(lit, item, per_query=novelty.PER_QUERY, limit=30)  # type: ignore[arg-type]
    sent = [q for src in service.corpus_sources.values() for q in src.queries]
    return sent, [w.key for w in got["works"]]


@pytest.mark.parametrize("set_name", ["novelty-prior", "novelty-fresh"])
async def test_retrieval_does_not_depend_on_the_gold_fields(set_name: str) -> None:
    items = list(load_set(set_name).items)
    corpus = _corpus(items)
    found = 0
    for item in items:
        sent, ranked = await _retrieve(items, corpus, item)
        sent_canary, ranked_canary = await _retrieve(items, corpus, _canary(item))
        assert sent == sent_canary, item.id
        assert ranked == ranked_canary, item.id
        joined = " ".join(sent_canary).casefold()
        for canary in (CANARY_TITLE, CANARY_ID, CANARY_DOI, "2999.99999", "canary"):
            assert canary.casefold() not in joined, (item.id, canary)
        # the source paper is in the corpus under its real title: retrieval can find it by the card alone
        found += any(novelty.is_source(w, item) for w in corpus if w.key in ranked)
    assert found >= 1


def test_the_runners_pass_only_the_card_to_the_pipeline_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    """``retrieve`` hands the pipeline lookup the idea card and nothing else of the item."""
    seen: list[dict[str, Any]] = []

    async def lookup(service: Any, card: dict[str, Any], **kw: Any) -> Any:
        seen.append(card)
        return SimpleNamespace(works=[], outgoing_queries=[], errors={}, any_queries=[], citation_lookups=[])

    monkeypatch.setattr(novelty.adapters, "verify_literature", lookup)
    item = load_set("novelty-prior").items[0]
    import asyncio

    asyncio.run(novelty.retrieve(SimpleNamespace(service=object()), item, per_query=10, limit=15))  # type: ignore[arg-type]
    assert seen == [item.idea.as_card()]
    flat = repr(seen).casefold()
    assert item.source_title.casefold() not in flat
    assert all(i.split(":", 1)[1].casefold() not in flat for i in item.source_ids)


def test_venue_tier_point_never_contains_the_source_title() -> None:
    """The venue-tier ``point`` is a paraphrase written for Orange: no point field may contain the
    source paper's title (the gold label never reaches the system under test)."""
    from orange_evals.datasets import dataset_path, load_dataset

    path = dataset_path("venue-tier")
    if not path.is_file():
        path = Path(__file__).parent / "fixtures" / "venue-tier" / "venue-tier.v0.jsonl"
    ds = load_dataset(path, "venue-tier")
    for it in ds:
        title = it.source.title.casefold()
        for text in (
            it.point.title,
            it.point.problem,
            it.point.hypothesis,
            it.point.method,
            it.point.claimed_increment,
        ):
            assert title not in text.casefold(), it.id
