"""Cost baseline run (plan M0 P1-4): explore N points on a scratch workspace and write the report.

    uv run python scripts/cost_baseline.py                          # demo runtime, 20 points, 3 directions
    uv run python scripts/cost_baseline.py --points 30 --rounds 3
    uv run python scripts/cost_baseline.py --runtime real           # configured models + live literature APIs, cap 30 CNY
    uv run python scripts/cost_baseline.py --runtime real --max-cost 80
    uv run python scripts/cost_baseline.py --direction "..." --direction "..."

The run creates a throw-away workspace (no git, not registered) under the output folder, sets one
research direction after the other (by default three, one of them computational engineering, as
P1-4 asks: "at least 20 points, 3 directions"), runs an exploration with quick verification for each
until the workspace holds at least ``--points`` points (or ``--max-jobs`` explorations ran), answers
the scope question with the first sub-direction, and stops early when a whole pass over the
directions added no point (``stopped: no_new_points``; the deterministic demo explorer proposes the
same cards for every direction, so a demo run ends with about a dozen points), or when the cost cap
is reached (``stopped: budget_exhausted``). It writes::

    evals/results/cost-baseline-<UTC stamp>/report.json   orange_core.budget.report.BudgetReport
    evals/results/cost-baseline-<UTC stamp>/report.md     a short summary
    evals/results/cost-baseline-<UTC stamp>/run.json      runtime, directions, jobs, points

``evals/results/`` is git-ignored. With ``--runtime demo`` (default) every model call is scripted and
the literature is an offline corpus: the numbers only check the tooling (costs come from the demo
price of 0.002 USD per 1k tokens). ``--runtime real`` spends real money on the configured providers
and sends keyword queries to the literature APIs (``[literature] external_search = keywords_only``):
it needs models routed in ``~/.orange/config.toml`` (``orange provider add`` / ``orange model``).

Cost cap: ``--max-cost <CNY>`` becomes the scratch workspace's ``[budget] project_limit`` (currency
CNY). With ``--runtime real`` it defaults to :data:`REAL_DEFAULT_MAX_COST` (30 CNY); the demo runtime
has no cap unless one is given. The budget is checked before every model call, so the exploration
pauses once the cap is spent (calls already running in parallel are still charged, so the total can
end slightly above the cap) and the run stops with ``stopped: budget_exhausted``.

Exit status: 0 when the report was written, 2 when the runtime is unavailable, 1 on other failures.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
EVALS_DIR = REPO_ROOT / "evals"
DEFAULT_OUT = EVALS_DIR / "results"

#: Cost cap (CNY) of a ``--runtime real`` run without ``--max-cost``.
REAL_DEFAULT_MAX_COST = 30.0
CAP_CURRENCY = "CNY"

DEFAULT_DIRECTIONS = (
    "Retrieval-augmented generation for answering questions about scientific papers",
    "Graph neural networks for molecular property prediction with few labels",
    "Machine-learned surrogate models for finite-element simulation of composite laminates",
)


def _answer(question: Any) -> str | tuple[str, int | None]:
    """Unattended answers: the first sub-direction / option, else a neutral instruction."""
    if getattr(question, "category", None) is not None and str(question.category) == "scope":
        return "1"
    options = list(getattr(question, "options", []) or [])
    if options:
        return options[0], 0
    return "No preference: choose the most common setting and record it as an assumption."


def resolve_max_cost(runtime: str, max_cost: float | None) -> float | None:
    """The cost cap of a run (CNY): ``max_cost`` if given, else 30 CNY for the real runtime, else none."""
    if max_cost is not None:
        if not math.isfinite(max_cost) or max_cost <= 0:
            raise ValueError("--max-cost must be a positive amount")
        return float(max_cost)
    return REAL_DEFAULT_MAX_COST if runtime == "real" else None


def _check_real_prices(app: Any) -> None:
    """Even implicit presets need verifiable prices for an unattended capped run."""
    from orange_core.errors import OrangeError
    from orange_core.models import ModelCatalog, plan_panel, resolve_role
    from orange_evals.runtime import RuntimeUnavailable

    try:
        catalog = ModelCatalog.load(app_config=app)
        roles = {"explorer", "novelty_critic", "direction_clarifier", "venue_assessor", "literature_scout"}
        roles.update(r for r in app.models.roles.keys() | app.models.fallbacks.keys() if r.startswith("explorer."))
        for role in sorted(roles):
            plan = resolve_role(role, app=app, catalog=catalog, required=False)
            catalog.require_prices(plan.models, strict=True)
        catalog.require_prices(plan_panel("judge", app=app, catalog=catalog).members, strict=True)
    except OrangeError as exc:
        raise RuntimeUnavailable(f"{exc.code}: {exc}") from None


async def run_baseline(
    *,
    runtime: str,
    points: int,
    directions: list[str],
    rounds: int,
    max_jobs: int,
    out_dir: Path,
    workspace_dir: Path | None = None,
    max_cost: float | None = None,
) -> dict[str, Any]:
    """Run the explorations and write the report; returns ``{"dir", "report", "run"}``.

    ``max_cost`` (CNY) is the scratch workspace's project budget (see the module docstring)."""
    if str(EVALS_DIR) not in sys.path:
        sys.path.insert(0, str(EVALS_DIR))
    from orange_core.budget import BudgetService
    from orange_core.budget.report import build_report
    from orange_core.config import VenueTarget
    from orange_core.events import Actor
    from orange_core.explore.contracts import ExploreParams
    from orange_core.explore.pipelines import explore_pipeline
    from orange_core.explore.testing import AutoAnswerJobContext
    from orange_core.literature import LiteratureService
    from orange_evals.runtime import make_env, new_workspace, services_for

    max_cost = resolve_max_cost(runtime, max_cost)
    env = make_env(runtime)  # type: ignore[arg-type]
    if env.kind == "real":
        env.require(["explorer", "novelty_critic", "direction_clarifier", "venue_assessor"], panel=True)
        _check_real_prices(env.app_config)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    run_dir = out_dir / f"cost-baseline-{stamp}"
    run_dir.mkdir(parents=True, exist_ok=False)
    ws_root = workspace_dir or (run_dir / "workspace")
    ws = new_workspace(ws_root, name="cost-baseline")
    cfg = ws.config.model_copy(deep=True)
    cfg.venues.targets = [VenueTarget(id="tier/ccf-b-ai-ml-conf")]
    cfg.points.verify_depth = "quick"
    cfg.budget.currency = CAP_CURRENCY
    cfg.budget.project_limit = max_cost
    ws.save_config(cfg)
    literature = (
        LiteratureService.create(workspace=ws, app_config=env.app_config, secrets=env.secrets)
        if env.kind == "real"
        else None
    )
    services = services_for(ws, env, literature)
    jobs: list[dict[str, Any]] = []
    stopped = "max_jobs"
    idle = 0
    try:
        for i in range(max_jobs):
            if len(ws.state.points.points) >= points:
                stopped = "points_reached"
                break
            if idle >= len(directions):
                stopped = "no_new_points"  # a whole pass over the directions added nothing
                break
            text = directions[i % len(directions)]
            view = services.direction.get()
            if view.text != text:
                services.direction.set_text(text, expected_revision=view.revision, actor=Actor.user("cli"))
            job = services.jobs.create("explore", {"max_rounds": rounds}, actor=Actor.user("cli"))
            ctx = AutoAnswerJobContext(services, job.id, answer=_answer)
            result = await explore_pipeline(
                ctx, services, ExploreParams(job_id=job.id, max_rounds=rounds, depth="quick")
            )
            jobs.append(
                {
                    "job": job.id,
                    "direction": text,
                    "outcome": result.outcome,
                    "reason": result.reason,
                    "rounds": result.rounds,
                    "points_added": list(result.points_added),
                    "points_verified": list(result.points_verified),
                }
            )
            if result.outcome == "paused" and result.reason == "budget":
                stopped = "budget_exhausted"  # the cost cap (project budget) is spent
                break
            idle = 0 if result.points_added else idle + 1
        else:
            if len(ws.state.points.points) >= points:
                stopped = "points_reached"
    finally:
        if literature is not None:
            await literature.aclose()
    report = build_report(BudgetService(ws))
    run_info = {
        "runtime": env.describe(),
        "points_requested": points,
        "points": len(ws.state.points.points),
        "directions": directions,
        "rounds_per_job": rounds,
        "max_cost": max_cost,
        "max_cost_currency": CAP_CURRENCY,
        "stopped": stopped,
        "jobs": jobs,
        "workspace": str(ws_root),
        "created_at": stamp,
    }
    (run_dir / "report.json").write_text(
        json.dumps(report.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    (run_dir / "run.json").write_text(json.dumps(run_info, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (run_dir / "report.md").write_text(render_markdown(report.model_dump(mode="json"), run_info), encoding="utf-8")
    return {"dir": run_dir, "report": report, "run": run_info}


def _fmt(value: Any, digits: int = 2) -> str:
    if value is None:
        return "-"
    if isinstance(value, float):
        return f"{value:.{digits}f}"
    return str(value)


def render_markdown(report: dict[str, Any], run: dict[str, Any]) -> str:
    """A developer summary (English, like the other eval reports)."""
    cur = report["currency"]
    target = report["target"]
    lines = [
        f"# Cost baseline ({run['runtime'].get('kind', '?')} runtime)",
        "",
        f"- points: {run['points']} (asked for {run['points_requested']}; stopped: {run['stopped']}), "
        f"jobs: {len(run['jobs'])}, "
        f"model calls: {report['totals']['calls']}, total cost: {_fmt(report['totals']['cost'])} {cur}",
        f"- literature requests: {report['totals']['literature'] or '{}'}",
        "- cost cap: "
        + (
            f"{_fmt(run['max_cost'])} {run.get('max_cost_currency', 'CNY')} (project budget of the scratch workspace)"
            if run.get("max_cost") is not None
            else "none"
        ),
        f"- target (P50 cost of verifying one point <= {_fmt(target['target'])} {cur}): **{target['status']}** "
        f"(P50 {_fmt(target['p50'])} {cur} over {target['verifications']} verifications)",
        "",
        "| per | n | cost P50 | cost P90 | tokens P50 | tokens P90 | literature P50 | literature P90 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for key in ("per_point", "per_point_all_in", "per_verification"):
        m = report[key]
        lines.append(
            f"| {key} | {m['units']} | {_fmt(m['cost']['p50'])} | {_fmt(m['cost']['p90'])} | "
            f"{_fmt(m['tokens']['p50'], 0)} | {_fmt(m['tokens']['p90'], 0)} | "
            f"{_fmt(m['literature']['p50'], 1)} | {_fmt(m['literature']['p90'], 1)} |"
        )
    lines += [
        "",
        "| stage | one unit is | n | cost P50 | cost P90 | literature P50 |",
        "|---|---|---|---|---|---|",
    ]
    for row in report["stages"]:
        m = row["metrics"]
        unit = {"point": "a point in a job", "card": "a card before it is a point", "job": "a job"}.get(
            row.get("unit", ""), row.get("unit", "?")
        )
        lines.append(
            f"| {row['stage']} | {unit} | {m['units']} | {_fmt(m['cost']['p50'])} | {_fmt(m['cost']['p90'])} | "
            f"{_fmt(m['literature']['p50'], 1)} |"
        )
    if run["runtime"].get("kind") == "demo":
        lines += ["", "Demo runtime: scripted calls and an offline corpus; the numbers only check the tooling."]
    if report["notes"]:
        lines += ["", f"Notes: {', '.join(report['notes'])}"]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--runtime", choices=("demo", "real"), default="demo")
    parser.add_argument("--points", type=int, default=20, help="stop once the workspace has this many points")
    parser.add_argument("--direction", action="append", default=None, help="research direction (repeatable)")
    parser.add_argument("--rounds", type=int, default=2, help="exploration rounds per job")
    parser.add_argument("--max-jobs", type=int, default=12, help="at most this many explorations")
    parser.add_argument(
        "--max-cost",
        type=float,
        default=None,
        metavar="CNY",
        help=f"stop once this much is spent (project budget; default {REAL_DEFAULT_MAX_COST:g} CNY with "
        "--runtime real, none with the demo runtime)",
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help=f"results folder (default {DEFAULT_OUT})")
    parser.add_argument("--home", type=Path, default=None, help="ORANGE_HOME for the run (default: a temp dir)")
    args = parser.parse_args(argv)
    import os

    if args.home is not None:
        os.environ["ORANGE_HOME"] = str(args.home)
    elif args.runtime == "demo" and "ORANGE_HOME" not in os.environ:
        os.environ["ORANGE_HOME"] = tempfile.mkdtemp(prefix="orange-cost-baseline-")
    try:
        max_cost = resolve_max_cost(args.runtime, args.max_cost)
    except ValueError as exc:
        parser.error(str(exc))
    if str(EVALS_DIR) not in sys.path:
        sys.path.insert(0, str(EVALS_DIR))
    from orange_evals.runtime import RuntimeUnavailable

    try:
        out = asyncio.run(
            run_baseline(
                runtime=args.runtime,
                points=max(1, args.points),
                directions=args.direction or list(DEFAULT_DIRECTIONS),
                rounds=max(1, args.rounds),
                max_jobs=max(1, args.max_jobs),
                out_dir=args.out,
                max_cost=max_cost,
            )
        )
    except RuntimeUnavailable as exc:
        print(f"runtime unavailable: {exc}", file=sys.stderr)
        return 2
    report = out["report"]
    print(f"wrote {out['dir']}")
    print(
        f"points {out['run']['points']}, verification P50 {report.target.p50} {report.currency} "
        f"(target {report.target.target}): {report.target.status}; stopped: {out['run']['stopped']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
