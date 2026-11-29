"""A sanitised fixture replays the live ranking (``orange_evals.replay_check``, docs/dev/NOVELTY-RETRIEVAL.md
§8), checked on an invented OpenAlex corpus with abstracts (written for this test, licence-clean): the
raw recording of a live lookup and its copy sanitised like a committed fixture give the same ranked pool
and send the same requests; the old rules (abstracts dropped) do not."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest
from orange_evals import adapters
from orange_evals.httpfixtures import FixtureStore
from orange_evals.literature import fixture_path, open_literature
from orange_evals.replay_check import compare, sanitized_copy

CARD = {
    "title": "Kelp canopy mapping from synthetic aperture radar backscatter",
    "problem": "Optical satellites miss kelp canopies under cloud cover, so coastal managers lack monthly maps.",
    "hypothesis": "Radar backscatter separates floating kelp canopies from open water at 10 m resolution.",
    "method": "Train a segmentation network on Sentinel-1 backscatter with labels from cloud-free Landsat scenes.",
    "claimed_delta": "Cloud-independent kelp canopy maps.",
}
FILLER = "The authors discuss limitations and outline future work in a short closing section."

#: OpenAlex W id → (title, abstract or None, cited_by, references, found by keyword search)
CORPUS: dict[str, tuple[str, str | None, int, list[str], bool]] = {
    "W900": (  # the closest work: the idea in other words, reached only through the citation graph
        "Floating macroalgae under clouds: a C-band study",
        "We map floating kelp canopies under cloud cover from Sentinel-1 synthetic aperture radar "
        "backscatter. A segmentation network trained with labels from cloud-free Landsat scenes gives "
        "monthly, cloud-independent maps that separate kelp from open water at 10 m resolution. " + FILLER,
        40,
        [],
        False,
    ),
    "W800": ("Kelp canopy backscatter mapping with radar", None, 500, [], True),  # title match, no abstract
}
for _n in range(1, 6):  # generic all-terms hits; three of them cite W900
    CORPUS[f"W{_n}"] = (
        f"Kelp canopy backscatter mapping: regional report {_n}",
        "A regional report on kelp canopy mapping with backscatter measurements from field campaigns, "
        "boats and aircraft; budgets and staffing are discussed. " + FILLER,
        100 - _n,
        ["W900"] if _n <= 3 else [],
        True,
    )
for _n in range(10, 22):  # off-topic works sharing single words with the any-term query
    _word = ["network", "maps", "synthetic", "segmentation", "radar", "aperture"][_n % 6]
    CORPUS[f"W{_n}"] = (
        f"A {_word} study in finance {_n}",
        f"We use {_word} methods for portfolio risk in equity markets and bond pricing. " + FILLER,
        200 + _n,
        [],
        True,
    )


def _record(wid: str) -> dict[str, Any]:
    title, abstract, cited, refs, _ = CORPUS[wid]
    index: dict[str, list[int]] = {}
    for pos, word in enumerate((abstract or "").split()):
        index.setdefault(word, []).append(pos)
    return {
        "id": f"https://openalex.org/{wid}",
        "doi": f"https://doi.org/10.5555/{wid.lower()}",
        "title": title,
        "publication_year": 2021,
        "type": "article",
        "cited_by_count": cited,
        "abstract_inverted_index": index or None,
        "referenced_works": [f"https://openalex.org/{r}" for r in refs],
        "authorships": [{"author": {"display_name": "Ada Example"},
                         "raw_affiliation_strings": ["Kelp Lab, ada@example.org"]}],
    }


def _text(wid: str) -> str:
    title, abstract, *_ = CORPUS[wid]
    return f"{title} {abstract or ''}".casefold()


def _handle(request: httpx.Request) -> httpx.Response:
    params, path = request.url.params, request.url.path
    if path.startswith("/works/"):  # singleton: references of one work
        wid = path.rsplit("/", 1)[1]
        if wid not in CORPUS:
            return httpx.Response(404, json={})
        rec = _record(wid)
        return httpx.Response(200, json={k: rec[k] for k in ("id", "doi", "referenced_works")})
    if "search.title_and_abstract" in params:
        query = params["search.title_and_abstract"]
        if " OR " in query:
            terms = [t.strip('"').casefold() for t in query.split(" OR ")]
            scored = [(sum(t in _text(w) for t in terms), CORPUS[w][2], w) for w in CORPUS if CORPUS[w][4]]
            hits = [w for s, _, w in sorted(scored, key=lambda x: (-x[0], -x[1])) if s]
        else:
            terms = query.casefold().split()
            hits = sorted((w for w in CORPUS if CORPUS[w][4] and all(t in _text(w) for t in terms)),
                          key=lambda w: -CORPUS[w][2])
        hits = hits[: int(params["per_page"])]
        return httpx.Response(200, json={"meta": {"count": len(hits)}, "results": [_record(w) for w in hits]})
    filt = params.get("filter", "")
    if filt.startswith("openalex:"):
        wanted = filt.removeprefix("openalex:").split("|")
        return httpx.Response(200, json={"results": [_record(w) for w in wanted if w in CORPUS]})
    if filt.startswith("cites:"):
        cited = [c.removeprefix("cites:") for c in filt.split(",")]
        return httpx.Response(200, json={"results": [_record(w) for w in CORPUS if all(c in CORPUS[w][3] for c in cited)]})
    return httpx.Response(400, json={"error": f"unexpected request {request.url}"})


async def _raw_recording(tmp_path: Path) -> FixtureStore:
    """A live lookup of the card, recorded raw (abstracts kept), as ``diagnose_novelty.py`` records."""
    raw_dir = tmp_path / "raw"
    lit = open_literature("novelty-prior", "record", scratch=tmp_path / "s", fixtures_dir=raw_dir,
                          sanitize=False, sources=["openalex"])
    lit.transport.inner = httpx.MockTransport(_handle)  # type: ignore[union-attr]
    await adapters.verify_literature(lit.service, dict(CARD), limit=1000, per_query=adapters.CARD_PER_QUERY)
    await lit.aclose()
    return FixtureStore.load(fixture_path("novelty-prior", "keywords_only", raw_dir))


@pytest.fixture(scope="module")
def raw(tmp_path_factory: pytest.TempPathFactory) -> FixtureStore:
    return asyncio.run(_raw_recording(tmp_path_factory.mktemp("raw")))


def _closest(work: Any, _item: dict[str, Any]) -> bool:
    return work.ids.openalex == "W900"


async def test_the_sanitised_replay_ranks_exactly_like_the_live_run(raw: FixtureStore, tmp_path: Path) -> None:
    assert any(b"floating" in ex.content for ex in raw.exchanges.values())  # the raw recording has abstracts
    items = [{"id": "kelp", "card": CARD}]
    [row] = await compare(raw, "novelty-prior", items, sources=["openalex"], is_source=_closest,
                          workdir=tmp_path / "with")
    assert row.same_ranking and row.same_requests and not row.replay_misses
    assert len(row.live) > 15 and row.live_rank == row.replay_rank == 2  # after the precise title match
    # the old rules (abstracts dropped): the local ordering cannot act, the closest work falls back and
    # the citation stage starts from other seeds
    [old] = await compare(raw, "novelty-prior", items, sources=["openalex"], profiles=False,
                          is_source=_closest, workdir=tmp_path / "without")
    assert not old.same_ranking and old.replay_rank is not None and old.replay_rank > 2


def test_the_sanitised_copy_holds_no_abstract_text_and_no_contact_data(raw: FixtureStore, tmp_path: Path) -> None:
    from orange_core.explore.pipelines import idea_vocabulary

    clean = sanitized_copy(raw, tmp_path / "clean.jsonl", idea_vocabulary(CARD))
    body = b"\n".join(ex.content for ex in clean.exchanges.values())
    for text in (b"floating kelp", b"boats", b"portfolio risk", b"ada@example.org", b"Kelp Lab"):
        assert text not in body, text
    assert b"Floating macroalgae under clouds" in body  # titles stay
    assert b"orange_abstract_profile" in body and clean.profile_header is not None
