"""The verify pipeline's novelty lookup end to end, offline: the real :class:`LiteratureService` and
OpenAlex connector over an HTTP mock of an invented corpus **with abstracts** (written for this test, so
licence-clean).

The committed eval fixtures carry no abstracts (``evals/README.md``), so an offline eval replay cannot
exercise the local ordering, and its citation stage starts from other seeds than a live run. This test
covers what the replay cannot: the any-term query, the citation-graph stage, the local ordering against
the whole card and the place of a precise title match without abstract — a regression in any of them
fails here. The corpus models the cases of ``docs/dev/NOVELTY-RETRIEVAL.md``: the closest prior work
shares the idea but not the searched words (only the citation graph reaches it), one work misses one
term of every all-terms query (only the any-term query finds it), and a record without abstract has the
idea's title."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import respx
from orange_core.config import LiteratureSection
from orange_core.explore import pipelines
from orange_core.literature.service import LiteratureService
from orange_core.literature.testing import make_test_http

CARD = {
    "title": "Kelp canopy mapping from synthetic aperture radar backscatter",
    "problem": "Optical satellites miss kelp canopies under cloud cover, so coastal managers lack monthly maps.",
    "hypothesis": "Radar backscatter separates floating kelp canopies from open water at 10 m resolution.",
    "method": "Train a segmentation network on Sentinel-1 backscatter with labels from cloud-free Landsat scenes.",
    "claimed_delta": "Cloud-independent kelp canopy maps.",
}
FILLER = "The authors discuss limitations and outline future work in a short closing section."

#: OpenAlex W id → (title, abstract or None, cited_by, references, searchable)
CORPUS: dict[str, tuple[str, str | None, int, list[str], bool]] = {
    # the closest prior work: the idea in other words, never returned by a keyword search
    "W900": (
        "Floating macroalgae under clouds: a C-band study",
        "We map floating kelp canopies under cloud cover from Sentinel-1 synthetic aperture radar "
        "backscatter. A segmentation network trained with labels from cloud-free Landsat scenes gives "
        "monthly, cloud-independent maps that separate kelp from open water at 10 m resolution for "
        "coastal managers. " + FILLER,
        40,
        [],
        False,
    ),
    # precise title match, no abstract (a Crossref-only style record)
    "W800": ("Kelp canopy backscatter mapping with radar", None, 500, [], True),
    # misses "mapping": only the any-term query can find it
    "W700": (
        "Canopy extent of kelp forests from radar",
        "Kelp canopy extent from synthetic aperture radar backscatter with a segmentation network; the "
        "canopy maps follow seasonal change along the coast. " + FILLER,
        30,
        [],
        True,
    ),
    # later work citing two of the first hits (W800 and W1 lead the ranking the seeds come from)
    "W950": (
        "Kelp canopy dynamics from radar time series",
        "Radar time series of kelp canopies show seasonal dynamics; we compare backscatter with field "
        "surveys of canopy cover. " + FILLER,
        5,
        ["W800", "W1"],
        False,
    ),
}
for _n in range(1, 6):  # the all-terms hits: on topic, but generic; three of them cite W900
    CORPUS[f"W{_n}"] = (
        f"Kelp canopy backscatter mapping: regional report {_n}",
        "A regional report on kelp canopy mapping with backscatter measurements from field campaigns, "
        "boats and aircraft; budgets and staffing are discussed. " + FILLER,
        100 - _n,
        ["W900", "W60"] if _n <= 3 else ["W60"],
        True,
    )
for _n in range(10, 40):  # off-topic works sharing single words with the any-term query
    _word = ["network", "maps", "synthetic", "segmentation", "radar", "aperture"][_n % 6]
    CORPUS[f"W{_n}"] = (
        f"A {_word} study in finance {_n}",
        f"We use {_word} methods for portfolio risk in equity markets and bond pricing. " + FILLER,
        200 + _n,
        [],
        True,
    )
CORPUS["W60"] = ("Coastal ecology handbook", "A handbook of coastal ecology for students. " + FILLER, 900, [], False)


def _record(wid: str) -> dict[str, Any]:
    title, abstract, cited, refs, _ = CORPUS[wid]
    index: dict[str, list[int]] = {}
    for pos, word in enumerate((abstract or "").split()):
        index.setdefault(word, []).append(pos)
    return {
        "id": f"https://openalex.org/{wid}",
        "doi": f"https://doi.org/10.5555/{wid.lower()}",
        "title": title,
        "display_name": title,
        "publication_year": 2021,
        "type": "article",
        "cited_by_count": cited,
        "abstract_inverted_index": index or None,
        "referenced_works": [f"https://openalex.org/{r}" for r in refs],
    }


def _text(wid: str) -> str:
    title, abstract, *_ = CORPUS[wid]
    return f"{title} {abstract or ''}".casefold()


def _handler(sent: list[httpx.Request]) -> Any:
    def handle(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        params = request.url.params
        path = request.url.path
        if path.startswith("/works/"):  # singleton: references of one work
            wid = path.rsplit("/", 1)[1]
            if wid not in CORPUS:
                return httpx.Response(404, json={})
            rec = _record(wid)
            return httpx.Response(200, json={k: rec[k] for k in ("id", "doi", "referenced_works")})
        if "search.title_and_abstract" in params:
            query = params["search.title_and_abstract"]
            if " OR " in query:  # any-term: most shared terms first
                terms = [t.strip('"').casefold() for t in query.split(" OR ")]
                scored = [(sum(t in _text(w) for t in terms), CORPUS[w][2], w) for w in CORPUS if CORPUS[w][4]]
                hits = [w for s, _, w in sorted(scored, key=lambda x: (-x[0], -x[1])) if s]
            else:  # all terms required
                terms = query.casefold().split()
                hits = sorted(
                    (w for w in CORPUS if CORPUS[w][4] and all(t in _text(w) for t in terms)),
                    key=lambda w: -CORPUS[w][2],
                )
            hits = hits[: int(params["per_page"])]
            return httpx.Response(200, json={"meta": {"count": len(hits)}, "results": [_record(w) for w in hits]})
        filt = params.get("filter", "")
        if filt.startswith("openalex:"):
            wanted = filt.removeprefix("openalex:").split("|")
            return httpx.Response(200, json={"results": [_record(w) for w in wanted if w in CORPUS]})
        if filt.startswith("cites:"):
            cited = [c.removeprefix("cites:") for c in filt.split(",")]
            citing = [w for w in CORPUS if all(c in CORPUS[w][3] for c in cited)]
            return httpx.Response(200, json={"results": [_record(w) for w in citing]})
        return httpx.Response(400, json={"error": f"unexpected request {request.url}"})

    return handle


async def _lookup(tmp_path: Path) -> tuple[Any, list[httpx.Request]]:
    sent: list[httpx.Request] = []
    with respx.mock:
        respx.route(host="api.openalex.org").mock(side_effect=_handler(sent))
        service = LiteratureService(make_test_http(tmp_path, use_cache=False), LiteratureSection(sources=["openalex"]))
        found = await pipelines.verify_literature(service, dict(CARD))
    return found, sent


async def test_every_stage_of_the_novelty_lookup_offline(tmp_path: Path) -> None:
    found, sent = await _lookup(tmp_path / "a")
    keys = [w.ids.openalex for w in found.works]
    by_id = {w.ids.openalex: w for w in found.works}
    assert len(keys) == pipelines.VERIFY_WORKS

    # any-term query: sent first, and the only way to W700
    assert found.any_queries and found.outgoing_queries[0] == found.any_queries[0]
    assert "W700" in keys and found.hits[by_id["W700"].key] == [found.any_queries[0]]

    # citation stage: W900 is cited by three of the first hits, found by no search
    assert any("filter=openalex:W900" in c for c in found.citation_lookups)
    assert found.hits[by_id["W900"].key] == ["citations:co_referenced"]
    assert found.hits[by_id["W950"].key] == ["citations:co_citing"]  # cites two of the first hits

    # local ordering: the closest work by the whole card leads the readable works, although the
    # retrieval fusion (citation lists add no first places) puts it behind every search hit
    readable = [k for k in keys if CORPUS[k][1]]
    assert readable[0] == "W900"
    assert keys.index("W700") < min(keys.index(f"W{n}") for n in range(10, 40) if f"W{n}" in keys)

    # a precise title match without abstract keeps its retrieval place (first answer: first)
    assert keys[0] == "W800"

    # privacy: two searches of keywords (OpenAlex is metered: the any-term query and the first normal
    # query), then identifiers only
    searches = [r.url.params["search.title_and_abstract"] for r in sent if "search.title_and_abstract" in r.url.params]
    assert len(searches) == pipelines.METERED_SEARCHES
    assert searches[1] == pipelines.verify_queries(CARD)[0]
    for request in sent:
        assert set(request.url.params) <= {"search.title_and_abstract", "per_page", "select", "filter", "sort"}
        for value in request.url.params.values():
            assert CARD["problem"] not in value and CARD["hypothesis"] not in value

    # deterministic: the same requests and the same order on a second run
    again, sent_again = await _lookup(tmp_path / "b")
    assert [w.key for w in again.works] == [w.key for w in found.works]
    assert [str(r.url) for r in sent_again] == [str(r.url) for r in sent]
