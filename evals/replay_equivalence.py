"""Do the sanitised novelty fixtures replay the live ranking? (docs/dev/NOVELTY-RETRIEVAL.md §8)

    R=../Orange-agent-eval-recordings/novelty-2026-11-29
    uv run python evals/replay_equivalence.py novelty-prior --raw-dir $R/raw
    uv run python evals/replay_equivalence.py $R/heldout_ideas.json --raw-dir $R/raw --privacy full
    uv run python evals/replay_equivalence.py $R/postfreeze_ideas.json --raw-dir $R/raw --sources crossref,arxiv

For every item of a raw recording (abstracts kept, outside the repository: the replay of it is the live
ranking) it runs the verify pipeline's lookup on the raw recording and on a copy sanitised like a
committed fixture (abstracts replaced by their profiles over the items' card terms, contact data
removed; ``--no-profiles``: abstracts dropped, the rules before profiles) and compares the whole ranked
pool, the requests sent and the source paper's rank. Exit status 0 when every ranking and every request
sequence is identical, 1 otherwise. No network; the sanitised copy is written to a temporary directory
and deleted.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from diagnose_novelty import REPO, _is_source, _items
from orange_evals.httpfixtures import FixtureStore
from orange_evals.literature import fixture_path
from orange_evals.replay_check import compare


async def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("items", help="novelty-prior | novelty-fresh | path/to/items.json")
    ap.add_argument("--raw-dir", required=True, type=Path, help="dir of the raw recordings (outside the repo)")
    ap.add_argument("--privacy", default="keywords_only", choices=["keywords_only", "full"])
    ap.add_argument("--sources", default="openalex,crossref,arxiv,dblp")
    ap.add_argument("--no-profiles", action="store_true", help="drop abstracts instead (the old rules)")
    ap.add_argument("--out", type=Path, default=None, help="write the per-item comparison as JSON")
    args = ap.parse_args(argv)
    raw_dir = args.raw_dir.resolve()
    if raw_dir.is_relative_to(REPO.resolve()):
        ap.error("--raw-dir must lie outside the repository (raw recordings keep abstracts)")
    name, items = _items(args.items)
    raw = FixtureStore.load(fixture_path(name, args.privacy, raw_dir))
    if not raw.exchanges:
        ap.error(f"no raw recording {fixture_path(name, args.privacy, raw_dir)}")
    with tempfile.TemporaryDirectory(prefix="orange-replay-check-") as work:
        rows = await compare(
            raw,
            name,
            items,
            privacy=args.privacy,
            sources=args.sources.split(","),
            profiles=not args.no_profiles,
            is_source=_is_source,
            workdir=Path(work),
        )
    for r in rows:
        print(
            f"{r.id}: ranking {'same' if r.same_ranking else 'DIFFERS at ' + str(r.first_difference)}, "
            f"requests {'same' if r.same_requests else 'DIFFER'}, pool {len(r.live)}, "
            f"source rank live {r.live_rank} / replay {r.replay_rank}",
            flush=True,
        )

    def recall(ranks: list[int | None]) -> str:
        return f"{sum(1 for x in ranks if x is not None and x <= 10)}/{len(ranks)}"

    summary = {
        "items": name,
        "privacy": args.privacy,
        "sources": args.sources,
        "profiles": not args.no_profiles,
        "identical_rankings": f"{sum(r.same_ranking for r in rows)}/{len(rows)}",
        "identical_requests": f"{sum(r.same_requests for r in rows)}/{len(rows)}",
        "recall_at_10_live": recall([r.live_rank for r in rows]),
        "recall_at_10_replay": recall([r.replay_rank for r in rows]),
        "works_compared": sum(len(r.live) for r in rows),
    }
    print(json.dumps(summary))
    if args.out:
        args.out.write_text(
            json.dumps({"summary": summary, "items": [r.to_json() for r in rows]}, indent=1), encoding="utf-8"
        )
    return 0 if all(r.same_ranking and r.same_requests for r in rows) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
