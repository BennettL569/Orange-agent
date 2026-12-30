"""``uv run python evals/run.py <set>|all --runtime demo|real|replay [--offline|--record|--record-missing]
[--record-llm] [--limit N]``.

``--runtime replay`` replays LLM answers recorded by ``--runtime real --record-llm`` (one directory per
set under ``evals/fixtures/llm``, or ``--llm-dir``); its literature is always the offline fixtures.

Exit status: 0 = every enforced gate passed (skipped sets do not fail a run), 1 = a gate failed or
could not be computed, a set errored or a regression against ``--baseline`` was found, 2 = usage
error. On GitHub Actions a run that is not ``--quiet`` also writes one ``::error`` annotation per
failing absolute gate / erroring set, so the absolute §5.14 state is visible on a PR even where the
regression gate only blocks what got worse than the base.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import shutil
import sys
import tempfile
from collections.abc import Awaitable, Callable, Collection, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from orange_evals.datasets import SET_NAMES, DatasetError, dataset_path, load_set
from orange_evals.gates import BASELINE_ONLY_SETS, LITERATURE_SETS, compare_to_baseline
from orange_evals.report import new_run_dir, set_summary, write_report
from orange_evals.runners.base import RunContext, SetResult
from orange_evals.runtime import RuntimeUnavailable

__all__ = ["LITERATURE_SETS", "RUNNERS", "github_annotations", "main", "run_sets"]


def _runners() -> dict[str, Callable[[Any, RunContext], Awaitable[SetResult]]]:
    from orange_evals.runners import (
        ask_or_not,
        citation_fake,
        cite_support,
        novelty,
        provenance,
        provenance_review,
        review_rule,
        score_stability,
        venue_tier,
    )

    return {
        "citation-fake": citation_fake.run,
        "novelty-prior": novelty.run_prior,
        "novelty-fresh": novelty.run_fresh,
        "ask-or-not": ask_or_not.run,
        "score-stability": score_stability.run,
        "provenance": provenance.run,
        "provenance-review": provenance_review.run,
        "venue-tier": venue_tier.run,
        "cite-support": cite_support.run,
        "review-rule": review_rule.run,
    }


RUNNERS = SET_NAMES
#: Sets skipped when ``all`` is run with ``--runtime real`` (must be named explicitly to avoid extra
#: paid calls on scheduled workflows). ``demo`` and ``replay`` run them normally.
SKIP_IN_ALL_REAL = frozenset({"cite-support"})


async def run_sets(
    names: Sequence[str],
    ctx: RunContext,
    *,
    version: str = "v0",
    explicit: Collection[str] | None = None,
) -> list[SetResult]:
    runners = _runners()
    results = []
    for name in names:
        lit = f", literature {ctx.literature_mode}" if name in LITERATURE_SETS else ""
        ctx.log(f"== {name} (runtime {ctx.runtime}{lit})")
        if (
            ctx.runtime == "real"
            and name in SKIP_IN_ALL_REAL
            and explicit is not None
            and name not in explicit
        ):
            reason = (
                "skipped by 'all' under --runtime real (constructed baseline-only set; avoids extra "
                f"paid calls on scheduled runs — name '{name}' explicitly to run it)"
            )
            results.append(SetResult(set=name, status="skipped", reason=reason, runtime=ctx.runtime))
            ctx.log(f"   skipped: {reason}")
            continue
        try:
            ds = load_set(name, version)
        except DatasetError as exc:
            if name in BASELINE_ONLY_SETS and not dataset_path(name, version).is_file():
                reason = (
                    f"gold set not built yet ({dataset_path(name, version).name}); build it with "
                    "evals/build_venue_tier.py fetch + verify (needs OpenReview and dblp access), "
                    "then write the point paraphrases from the cached abstracts"
                )
                results.append(SetResult(set=name, status="skipped", reason=reason, runtime=ctx.runtime))
                ctx.log(f"   skipped: {reason}")
                continue
            results.append(SetResult(set=name, status="error", reason=str(exc), runtime=ctx.runtime))
            ctx.log(f"   error: {exc}")
            continue
        ctx.current_set = name
        try:
            res = await runners[name](ds, ctx)
        except RuntimeUnavailable as exc:
            res = SetResult(
                set=name,
                version=ds.header.version,
                status="skipped",
                reason=str(exc),
                runtime=ctx.runtime,
                n_items=len(ds),
            )
        except FileNotFoundError as exc:  # missing fixture in --offline mode
            res = SetResult(
                set=name,
                version=ds.header.version,
                status="error",
                reason=str(exc),
                runtime=ctx.runtime,
                n_items=len(ds),
            )
        finally:
            ctx.current_set = None
        res.item_ids = [it.id for it in ds.limit(ctx.limit).items]
        res.n_items = len(res.item_ids)
        results.append(res)
        if res.status != "ok":
            ctx.log(f"   {res.status}: {res.reason}")
        for g in res.gates:
            ctx.log(f"   {g['metric']} = {g['value']} ({g['op']} {g['threshold']}): {g['status']}")
    return results


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="evals/run.py", description="Run Orange's gold-set evaluations (plan §5.14)."
    )
    p.add_argument("sets", nargs="+", help=f"'all' or any of: {', '.join(SET_NAMES)}")
    p.add_argument(
        "--runtime",
        choices=["demo", "real", "replay"],
        default="demo",
        help="demo = scripted offline runtime; real = configured models via orange_runtime; "
        "replay = LLM answers recorded with --record-llm (offline literature)",
    )
    p.add_argument(
        "--record-llm",
        action="store_true",
        help="with --runtime real: record every LLM answer (and the routing) per set for --runtime replay",
    )
    p.add_argument(
        "--llm-dir",
        type=Path,
        default=None,
        help="root of the LLM recordings (default evals/fixtures/llm; one directory per set)",
    )
    mode = p.add_mutually_exclusive_group()
    mode.add_argument(
        "--offline", action="store_true", help="replay recorded literature HTTP fixtures (no network)"
    )
    mode.add_argument("--record", action="store_true", help="hit the live APIs and (re)record the fixtures")
    mode.add_argument(
        "--record-missing",
        action="store_true",
        help="replay the fixtures and record only the requests they lack (live)",
    )
    p.add_argument("--limit", type=int, default=None, help="first N items per set (stratified by label)")
    p.add_argument(
        "--privacy",
        choices=["keywords_only", "full"],
        default="keywords_only",
        help="literature external_search mode (fixtures are recorded per mode)",
    )
    p.add_argument("--version", default="v0", help="gold-set version (default v0)")
    p.add_argument("--out", type=Path, default=None, help="results base directory (default evals/results)")
    p.add_argument(
        "--baseline", type=Path, default=None, help="summary.json of the main branch (regression gate)"
    )
    p.add_argument(
        "--tolerance", type=float, default=0.0, help="allowed worsening per gated metric vs. baseline"
    )
    p.add_argument("--keep-scratch", action="store_true", help="keep the temporary workspaces")
    p.add_argument("-q", "--quiet", action="store_true")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    names: list[str] = []
    explicit: set[str] = set()
    for s in args.sets:
        if s == "all":
            names.extend(n for n in SET_NAMES if n not in names)
        elif s in SET_NAMES:
            explicit.add(s)
            if s not in names:
                names.append(s)
        else:
            print(f"unknown set {s!r}; choose from: all, {', '.join(SET_NAMES)}", file=sys.stderr)
            return 2
    if args.limit is not None and args.limit < 1:
        print("--limit must be >= 1", file=sys.stderr)
        return 2

    if args.record_llm and args.runtime != "real":
        print("--record-llm needs --runtime real", file=sys.stderr)
        return 2
    if args.runtime == "replay" and (args.record or args.record_missing):
        print("--runtime replay uses the offline literature fixtures; drop --record / --record-missing", file=sys.stderr)
        return 2

    scratch = Path(tempfile.mkdtemp(prefix="orange-evals-"))
    if args.runtime in ("demo", "replay"):
        # nothing of a demo run may touch the real ~/.orange or the keyring
        os.environ["ORANGE_HOME"] = str(scratch / "orange_home")
        os.environ["ORANGE_SECRETS_BACKEND"] = "memory"
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")

    literature_mode = (
        "replay"
        if args.offline or args.runtime == "replay"
        else ("record" if args.record else ("record-missing" if args.record_missing else "live"))
    )
    ctx = RunContext(
        runtime=args.runtime,
        literature_mode=literature_mode,  # type: ignore[arg-type]
        privacy=args.privacy,
        limit=args.limit,
        scratch=scratch,
        log=(lambda _m: None) if args.quiet else (lambda m: print(m, flush=True)),
        record_llm=args.record_llm,
        llm_dir=args.llm_dir,
    )
    started = datetime.now(UTC).replace(microsecond=0).isoformat()
    try:
        results = asyncio.run(run_sets(names, ctx, version=args.version, explicit=explicit))
    finally:
        if not args.keep_scratch:
            shutil.rmtree(scratch, ignore_errors=True)

    run_dir = new_run_dir(args.out)
    regressions = not_compared = None
    if args.baseline is not None:
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
        current = {
            "runtime": args.runtime,
            "literature_mode": literature_mode,
            "privacy": args.privacy,
            "limit": args.limit,
            "sets": [
                set_summary(r, literature_mode=literature_mode, privacy=args.privacy, limit=args.limit)
                for r in results
            ],
        }
        comparison = compare_to_baseline(current, baseline, tolerance=args.tolerance)
        regressions, not_compared = comparison["regressions"], comparison["not_compared"]
    env_info: dict[str, Any] = {}
    if ctx._env is not None:
        env_info = ctx._env.describe()
    summary = write_report(
        run_dir,
        results,
        started=started,
        runtime=args.runtime,
        literature_mode=literature_mode,
        privacy=args.privacy,
        limit=args.limit,
        regressions=regressions,
        not_compared=not_compared,
        extra={"runtime_info": env_info, "scratch_kept": str(scratch) if args.keep_scratch else None},
    )
    print(f"\nreport: {run_dir / 'summary.md'}")
    print(f"overall: {summary['overall']}")
    if os.environ.get("GITHUB_ACTIONS") == "true" and not args.quiet:
        for line in github_annotations(summary):
            print(line)
    return 0 if summary["overall"] == "pass" else 1


def _gh_escape(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def github_annotations(summary: dict[str, Any]) -> list[str]:
    """``::error`` workflow commands for every failing enforced gate and erroring set (absolute
    state; the PR regression gate itself blocks only what is worse than the base commit)."""
    out = []
    title = "§5.14 gate (absolute)"
    for s in summary.get("sets", []):
        if s.get("status") == "error":
            message = f"set {s['set']} errors: {s.get('reason')}"
            out.append(f"::error title={title}::{_gh_escape(message)}")
            continue
        for g in s.get("gates", []):
            failed = g["status"] == "fail" or (g["status"] == "n/a" and g.get("enforced", True))
            if not failed:
                continue
            value = "not computed" if g["value"] is None else f"{g['value']:.4g}"
            out.append(
                f"::error title={title}::"
                + _gh_escape(
                    f"{s['set']} {g['metric']} = {value} fails the plan gate {g['op']} {g['threshold']} "
                    f"({g.get('plan')}) on this commit"
                )
            )
    return out
