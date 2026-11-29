"""Rebuild a committed literature fixture with the current sanitising rules (evals/README.md).

    R=../Orange-agent-eval-recordings/novelty-2026-11-29
    uv run python evals/rebuild_fixture.py novelty-prior --raw-dir $R/raw   # from a raw recording
    uv run python evals/rebuild_fixture.py citation-fake                    # the committed file again

With ``--raw-dir`` the fixture is rebuilt from the set's raw recording (``<set>.<privacy>.jsonl`` there,
abstracts kept, outside the repository): sanitised like a recording (abstracts replaced by their
profiles over the set's card terms, reference lists and contact data removed), plus the exchanges of
the committed fixture that the raw recording lacks (``--keep-committed``: re-hashed under the new salt,
or marked ``no_abstract_profiles`` when the committed fixture had none). Without it the committed
fixture itself is sanitised again (idempotent; the profiles already in it keep only the current card
terms, and the header names only the terms every profile keeps; abstracts are long gone, contact data
is removed). Then the fixture is pruned to the exchanges an offline run of the set
serves (demo runtime: the literature requests do not depend on the LLM outputs of these sets), and the
requests that run misses are listed; declare those that cannot be recorded yet in the header's
``not_recorded`` (``--declare-missing REASON``) or fetch them with ``evals/run.py <set>
--record-missing``. Writes ``evals/fixtures/http/<set>.<privacy>.jsonl``; no network.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from orange_core import __version__ as orange_core_version
from orange_evals import cli
from orange_evals import httpfixtures as HF
from orange_evals.datasets import EVALS_DIR
from orange_evals.literature import fixture_path, set_vocabulary
from orange_evals.runners.base import RunContext

REPO = EVALS_DIR.parent


async def _served(set_name: str, fixtures: Path, privacy: str, scratch: Path) -> tuple[set[str], set[str]]:
    """Keys an offline run of ``set_name`` over ``fixtures`` serves and misses."""
    served: set[str] = set()
    missed: set[str] = set()
    original = HF.ReplayTransport.handle_async_request

    async def handle(self: HF.ReplayTransport, request: object) -> object:
        try:
            return await original(self, request)  # type: ignore[arg-type]
        finally:
            served.update(self.served)
            missed.update(self.misses)

    HF.ReplayTransport.handle_async_request = handle  # type: ignore[method-assign,assignment]
    try:
        ctx = RunContext(runtime="demo", literature_mode="replay", privacy=privacy,  # type: ignore[arg-type]
                         scratch=scratch, fixtures_dir=fixtures, log=lambda _m: None)
        await cli.run_sets([set_name], ctx)
    finally:
        HF.ReplayTransport.handle_async_request = original  # type: ignore[method-assign]
    return served, missed


async def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("set", help="citation-fake | novelty-prior | novelty-fresh")
    ap.add_argument("--raw-dir", type=Path, default=None, help="dir of the raw recordings (outside the repo)")
    ap.add_argument("--privacy", default="keywords_only", choices=["keywords_only", "full"])
    ap.add_argument("--keep-committed", action="store_true",
                    help="with --raw-dir: also keep the committed exchanges the raw recording lacks")
    ap.add_argument("--declare-missing", default="", metavar="REASON",
                    help="declare every request the offline run misses as not_recorded, with this reason")
    ap.add_argument("--note", default="", help="replace the header's note")
    args = ap.parse_args(argv)
    target = fixture_path(args.set, args.privacy)
    committed = HF.FixtureStore.load(target)
    vocabulary = set_vocabulary(args.set)
    stamp = datetime.now(UTC).replace(microsecond=0).isoformat()
    if args.raw_dir is not None:
        raw_dir = args.raw_dir.resolve()
        if raw_dir.is_relative_to(REPO.resolve()):
            ap.error("--raw-dir must lie outside the repository (raw recordings keep abstracts)")
        source = HF.FixtureStore.load(fixture_path(args.set, args.privacy, raw_dir))
        if not source.exchanges:
            ap.error(f"no raw recording {fixture_path(args.set, args.privacy, raw_dir)}")
        spec = HF.ProfileSpec.new(vocabulary) if vocabulary else None
        what = f"rebuilt from the raw recording ({len(source.exchanges)} exchanges)"
    else:
        source = committed
        spec = committed.profile_spec(vocabulary) if vocabulary and committed.profile_header else None
        what = "sanitised again with the current rules"
    rebuilt = source.sanitized(target, profiles=spec)
    # the committed file's history and declarations; the profile header as sanitized() computed it
    # (only the terms every profile keeps: a committed fixture's profiles cannot gain new card terms)
    profiles_head = rebuilt.header.get("abstract_profiles") if spec is not None else None
    rebuilt.header = dict(committed.header)
    if profiles_head is not None:
        rebuilt.header["abstract_profiles"] = profiles_head
    if args.raw_dir is not None and args.keep_committed:
        extra = [k for k in committed.exchanges if k not in rebuilt.exchanges]
        kept = committed.sanitized(target, keys=extra, profiles=spec)
        if spec is not None and extra:
            if committed.profile_header is None:
                for ex in kept.exchanges.values():  # their abstracts were dropped, not profiled
                    ex.no_profiles = HF.may_carry_abstracts(ex.content_type)
            else:  # re-keyed under the new salt: they keep only the committed vocabulary's terms
                rebuilt.header["abstract_profiles"] = committed.profile_coverage(spec).header()
        rebuilt.merge(kept.exchanges.values())
        what += f", plus {len(extra)} committed exchanges the raw recording lacks"
    with tempfile.TemporaryDirectory(prefix="orange-rebuild-") as work:
        work_dir = Path(work)
        rebuilt.path = fixture_path(args.set, args.privacy, work_dir / "fixtures")
        rebuilt.save()
        served, missed = await _served(args.set, work_dir / "fixtures", args.privacy, work_dir / "scratch")
    before = len(rebuilt.exchanges)
    rebuilt.exchanges = {k: ex for k, ex in rebuilt.exchanges.items() if k in served}
    declared = dict(rebuilt.header.get("not_recorded") or {})
    declared = {k: v for k, v in declared.items() if k in missed}
    if args.declare_missing:
        declared |= {k: args.declare_missing for k in sorted(missed) if k not in declared}
    if declared:
        rebuilt.header["not_recorded"] = declared
    else:
        rebuilt.header.pop("not_recorded", None)
    if args.note:
        rebuilt.header["note"] = args.note
    rebuilt.header["amended"] = [
        *rebuilt.header.get("amended", []),
        f"{stamp}: {what} by evals/rebuild_fixture.py (orange_core {orange_core_version}); pruned to the "
        f"exchanges an offline replay serves ({before} -> {len(rebuilt.exchanges)})",
    ]
    rebuilt.path = target
    rebuilt.save()
    print(f"wrote {target}: {len(rebuilt.exchanges)} exchanges, digest {rebuilt.digest()}")
    undeclared = sorted(k for k in missed if k not in declared)
    for key in sorted(missed):
        print(("declared " if key in declared else "MISSING  ") + key)
    return 1 if undeclared else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
