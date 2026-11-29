"""Novelty-retrieval diagnosis (docs/dev/NOVELTY-RETRIEVAL.md): where is the source paper, and why not
in the top 10?

    uv run python evals/diagnose_novelty.py novelty-prior --raw-dir /tmp/novelty-raw --live
    uv run python evals/diagnose_novelty.py heldout.json --raw-dir /tmp/novelty-raw            # replay
    uv run python evals/diagnose_novelty.py novelty-fresh --raw-dir DIR --sources crossref,arxiv --live

For every item it runs, on the same literature service:

* ``baseline`` — the retrieval of orange-core 0.1.0 (before 2026-11-28's changes): ``verify_queries(card)``
  + ``cheap_novelty_candidates`` with that version's parameters (:data:`BASELINE_PER_QUERY` works per
  query and source, OpenAlex for the first 2 searches), no any-term query, no citation graph, no local
  re-ranking;
* ``current`` — the verify pipeline's lookup as it is now (``pipelines.verify_literature``);
* ``--deep`` — every normal and any-term query again against Crossref and arXiv alone, 100 works deep
  (free services; OpenAlex is metered and is read only at the pipeline's own depth), and the source
  paper's own title + abstract (looked up by its arXiv id **after** the retrieval, for the diagnosis
  only) to tell which query terms the source does not contain.

and writes ``<out>.json`` with, per item and variant, every (query, source) answer list with the source's
rank in it, the fused rank, the pool size and the top 10.

The idea cards are the only input of the retrieval (``tests/test_no_leakage.py``); the source fields are
used to *find* the source in the results. Recordings keep abstracts (``sanitize=False``, the live
ranking reads them), so ``--raw-dir`` must lie outside the repository; a transient failure (429, 5xx,
timeout) is not recorded, so a later ``--live`` run fetches it again. Items: a gold set name
(``novelty-prior``, ``novelty-fresh``) or a JSON file ``{"items": [{"id", "field", "idea": {card},
"source_ids": [...], "source_titles": [...], "source_years": [...]}]}`` (e.g. held-out cards kept
outside the repository).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import httpx
from orange_core.explore import pipelines as P
from orange_core.literature import cheap_novelty_candidates, title_similarity
from orange_core.literature._text import light_stem, us_spelling
from orange_core.literature.keywords import extract_keywords
from orange_evals import httpfixtures as HF
from orange_evals.datasets import EVALS_DIR, load_set
from orange_evals.literature import open_literature

REPO = EVALS_DIR.parent
#: Works per query and source of the 0.1.0 verify pipeline (``CARD_PER_QUERY`` then).
BASELINE_PER_QUERY = 10


def _items(spec: str) -> tuple[str, list[dict[str, Any]]]:
    path = Path(spec)
    if path.suffix == ".json" and path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))["items"]
        return path.stem, [
            {
                "id": it["id"],
                "field": it.get("field", ""),
                "card": it["idea"],
                "ids": it["source_ids"],
                "titles": it["source_titles"],
                "years": it["source_years"],
            }
            for it in data
        ]
    ds = load_set(spec)
    return spec, [
        {
            "id": it.id,
            "field": it.field,
            "card": it.idea.as_card(),
            "ids": it.source_ids,
            "titles": [it.source_title],
            "years": [it.source_year],
        }
        for it in ds.items
    ]


def _is_source(work: Any, item: dict[str, Any]) -> bool:
    if set(work.aliases()) & set(item["ids"]):
        return True
    return any(
        title_similarity(work.title, t) >= 0.9
        and (work.year is None or any(abs(work.year - y) <= 1 for y in item["years"]))
        for t in item["titles"]
    )


def _stems(text: str) -> set[str]:
    out: set[str] = set()
    for term in extract_keywords(text or "", max_terms=5000):
        for part in (term, *term.split("-")):
            out.add(light_stem(us_spelling(part)))
    return out


class _Spy:
    """Records every (query, source) answer list of a lookup with the source's rank in it."""

    def __init__(self, service: Any, item: dict[str, Any]) -> None:
        self._service, self._item, self.lists = service, item, []

    async def search(self, query: str, **kw: Any) -> Any:
        res = await self._service.search(query, **kw)
        ranks = res.ranks or {}
        for req in res.requests:
            mine = sorted(
                (w for w in res.works if req.source in (ranks.get(w.key) or {})),
                key=lambda w: ranks[w.key][req.source],
            )
            rank = next((i for i, w in enumerate(mine, 1) if _is_source(w, self._item)), None)
            match = "semantic" if kw.get("semantic") else kw.get("match", "all")
            self.lists.append(
                {"query": query, "match": match, "source": req.source, "sent": req.query, "count": req.count,
                 "error": req.error, "rank": rank}
            )
        return res

    async def citation_neighbours(self, seeds: Any, **kw: Any) -> Any:
        res = await self._service.citation_neighbours(seeds, **kw)
        for nl in res.lists:
            rank = next((i for i, w in enumerate(nl.works, 1) if _is_source(w, self._item)), None)
            self.lists.append(
                {"query": f"citations:{nl.kind}", "match": "graph", "source": "openalex", "count": len(nl.works),
                 "rank": rank, "seeds": nl.seeds}
            )
        for q in res.requests:
            if q.error:
                self.lists.append(
                    {"query": f"citations:{q.query}", "match": "graph", "source": "openalex", "count": 0,
                     "error": q.error, "rank": None}
                )
        return res

    def outgoing_query(self, *args: Any, **kwargs: Any) -> Any:
        return self._service.outgoing_query(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._service, name)


def _skip_transient_failures() -> None:
    """Scratch recordings: do not keep 429 / 5xx / transport failures (fetched again next time)."""
    original = HF.RecordingTransport.handle_async_request

    async def handle(self: Any, request: httpx.Request) -> httpx.Response:
        key = HF.request_key(request.method, request.url)
        try:
            resp = await original(self, request)
        except httpx.TransportError:
            self.store.exchanges.pop(key, None)
            raise
        if resp.status_code == 429 or resp.status_code >= 500:
            self.store.exchanges.pop(key, None)
        return resp

    HF.RecordingTransport.handle_async_request = handle  # type: ignore[method-assign]


def classify(row: dict[str, Any], variant: str = "baseline") -> str:
    """Why the source is not in the top 10 of ``variant`` (``found`` when it is)."""
    got = row.get(variant) or {}
    rank = got.get("rank")
    if rank is not None and rank <= 10:
        return "found"
    if rank is not None:
        return "ranking"  # in the pool, below the top 10
    deep = row.get("deep") or []
    if any(d.get("rank") for d in deep):
        return "pool_depth"  # only deeper in an answer list than the pipeline reads
    if deep and row.get("source_text_words"):
        normal = [d for d in deep if d["match"] == "all"]
        if normal and all(d.get("missing_in_source") for d in normal):
            return "vocabulary"  # every normal query has a term the source does not contain
        return "engine_or_coverage"  # some query's terms are all in the source, the services did not return it
    return "not_in_pool"


async def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("items", help="novelty-prior | novelty-fresh | path/to/items.json")
    ap.add_argument("--raw-dir", required=True, type=Path, help="scratch dir of the raw recordings (outside the repo)")
    ap.add_argument("--live", action="store_true", help="fetch what the recording lacks (default: replay only)")
    ap.add_argument("--sources", default="openalex,crossref,arxiv,dblp")
    ap.add_argument("--privacy", default="keywords_only", choices=["keywords_only", "full"])
    ap.add_argument("--variants", default="baseline,current")
    ap.add_argument("--deep", action="store_true")
    ap.add_argument("--only", default="", help="comma-separated item ids (default: every item)")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)
    raw = args.raw_dir.resolve()
    if raw.is_relative_to(REPO.resolve()):
        ap.error("--raw-dir must lie outside the repository (raw recordings keep abstracts)")
    name, items = _items(args.items)
    if args.only:
        wanted = set(args.only.split(","))
        items = [it for it in items if it["id"] in wanted]
    mode = "record-missing" if args.live else "replay"
    if args.live:
        _skip_transient_failures()
    sources = args.sources.split(",")
    lit = open_literature(
        name, mode, scratch=Path(tempfile.mkdtemp(prefix="orange-diag-")), fixtures_dir=raw, sanitize=False,
        sources=sources, privacy=args.privacy,
    )
    service = lit.service
    rows: list[dict[str, Any]] = []
    started = time.monotonic()
    try:
        for item in items:
            card = dict(item["card"])
            row: dict[str, Any] = {"id": item["id"], "field": item["field"], "queries": P.verify_queries(card)}
            for variant in args.variants.split(","):
                spy = _Spy(service, item)
                if variant == "baseline":
                    found = await cheap_novelty_candidates(
                        spy, P.verify_queries(card), per_query=BASELINE_PER_QUERY, limit=1000,  # type: ignore[arg-type]
                        metered_searches=P.METERED_SEARCHES,
                    )
                else:
                    found = await P.verify_literature(spy, card, limit=1000, per_query=P.CARD_PER_QUERY)
                works = list(found.works)
                row[variant] = {
                    "rank": next((i for i, w in enumerate(works, 1) if _is_source(w, item)), None),
                    "pool": len(works),
                    "lists": spy.lists,
                    "any_queries": list(found.any_queries),
                    "citation_lookups": list(found.citation_lookups),
                    "outgoing": list(found.outgoing_queries),
                    "errors": dict(found.errors),
                    "top10": [[w.key, w.title, w.year, bool(w.abstract)] for w in works[:10]],
                }
            if args.deep:
                src_text = ""
                arxiv_id = next((k for k in item["ids"] if k.startswith("arxiv:")), None)
                if arxiv_id:  # after the retrieval: the diagnosis's own lookup, never a retrieval input
                    try:
                        work = await service.get(arxiv_id)
                        src_text = f"{work.title} {work.abstract or ''}" if work else ""
                    except Exception as exc:
                        row["source_lookup_error"] = str(exc)[:200]
                stems = _stems(src_text)
                deep: list[dict[str, Any]] = []
                wide = (row.get("current") or {}).get("any_queries") or []
                for query, match in [*((q, "all") for q in row["queries"]), *((q, "any") for q in wide)]:
                    for src in [s for s in ("crossref", "arxiv") if s in sources]:
                        try:
                            res = await service.search(query, sources=[src], limit=100, per_source_limit=100, match=match)
                            ws, err, sent = list(res.works), None, res.outgoing_query
                        except Exception as exc:
                            ws, err, sent = [], getattr(exc, "code", type(exc).__name__), query
                        missing = (
                            [t for t in sent.split() if not ({light_stem(t)} | {light_stem(p) for p in t.split("-")}) & stems]
                            if src_text
                            else None
                        )
                        deep.append(
                            {"query": query, "match": match, "source": src, "count": len(ws), "error": err,
                             "rank": next((i for i, w in enumerate(ws, 1) if _is_source(w, item)), None),
                             "missing_in_source": missing}
                        )
                row["deep"] = deep
                row["source_text_words"] = len(src_text.split())
            row["why"] = {v: classify(row, v) for v in args.variants.split(",")}
            rows.append(row)
            print(
                f"{item['id']}: "
                + " ".join(f"{v}={(row.get(v) or {}).get('rank')} ({row['why'][v]})" for v in args.variants.split(",")),
                flush=True,
            )
            if lit.store is not None and mode != "replay":
                lit.store.save()
    finally:
        await lit.aclose()
    out = args.out or raw / f"diagnosis-{name}-{args.privacy}.json"
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    summary = {
        v: f"{sum(1 for r in rows if (r.get(v) or {}).get('rank') and r[v]['rank'] <= 10)}/{len(rows)}"
        for v in args.variants.split(",")
    }
    print(json.dumps({"items": name, "recall_at_10": summary, "fixture_misses": len(lit.misses),
                      "seconds": round(time.monotonic() - started)}))
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
