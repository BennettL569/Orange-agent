"""Run reports: ``evals/results/<timestamp>/summary.json``, ``summary.md`` and ``<set>.json``."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from orange_evals.datasets import EVALS_DIR
from orange_evals.gates import BASELINE_ONLY_SETS, LITERATURE_SETS
from orange_evals.runners.base import SetResult

__all__ = ["DEMO_NOTE", "REPLAY_NOTE", "RESULTS_DIR", "new_run_dir", "set_summary", "write_report"]

RESULTS_DIR = EVALS_DIR / "results"

DEMO_NOTE = (
    "**Demo runtime**: LLM outputs are scripted by `orange_core.explore.demo` and do not depend on the "
    "prompt text. LLM-dependent metrics are plumbing checks (`info`), never compared with a baseline: "
    "**a prompt change is not evaluated by this run.** Only a `--runtime real` run measures prompts "
    "(see evals/README.md, regression gate)."
)

REPLAY_NOTE = (
    "**Replay runtime**: LLM answers are a real model's, recorded with `--runtime real --record-llm` "
    "(`evals/fixtures/llm/<set>/`); no model was called. LLM gates are enforced. A prompt or routing "
    "change since the recording is not evaluated: its requests miss the recording and count as failed "
    "units. Record again to measure it."
)


def new_run_dir(base: Path | None = None, now: datetime | None = None) -> Path:
    stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
    path = (base or RESULTS_DIR) / stamp
    n = 1
    while path.exists():
        n += 1
        path = (base or RESULTS_DIR) / f"{stamp}-{n}"
    path.mkdir(parents=True)
    return path


def set_summary(r: SetResult, *, literature_mode: str, privacy: str, limit: int | None) -> dict[str, Any]:
    """One set's entry of ``summary.json``: its numbers plus everything they depend on (what the
    baseline comparison checks before comparing)."""
    uses_literature = r.set in LITERATURE_SETS
    return {
        "set": r.set,
        "version": r.version,
        "status": r.status,
        "reason": r.reason,
        "runtime": r.runtime,
        "baseline_only": r.set in BASELINE_ONLY_SETS,
        "literature_mode": literature_mode if uses_literature else None,
        "privacy": privacy if uses_literature else None,
        "limit": limit,
        "n_items": r.n_items,
        "items_digest": r.digest,
        "fixture_digest": (r.config.get("literature") or {}).get("fixture_digest") if uses_literature else None,
        "fixture_replaces": (r.config.get("literature") or {}).get("fixture_replaces") if uses_literature else None,
        "metrics": r.metrics,
        "gates": r.gates,
        "notes": r.notes,
        "duration_s": r.duration_s,
        "llm_calls": r.llm_calls,
        "llm_cost_usd": r.llm_cost_usd,
        "run_errors": r.run_errors,
        "run_units": r.run_units,
        "run_unit": r.run_unit,
    }


def _fmt(v: Any) -> str:
    if v is None:
        return "–"
    if isinstance(v, float):
        return f"{v:.3f}"
    return str(v)


def _status_badge(g: dict[str, Any]) -> str:
    status = g["status"]
    if status == "n/a" and g.get("enforced", True):
        return "**FAIL** (not computed)"
    return {"pass": "PASS", "fail": "**FAIL**", "info": "info (demo)", "n/a": "n/a"}.get(status, status)


def render_markdown(summary: dict[str, Any], results: Sequence[SetResult]) -> str:
    lines = [
        "# Orange eval run",
        "",
        f"- started: {summary['started']}",
        f"- runtime: `{summary['runtime']}`; literature: `{summary['literature_mode']}` "
        f"(privacy `{summary['privacy']}`); limit: {summary['limit'] or 'none'}",
        f"- overall: **{summary['overall']}**",
        "",
    ]
    if summary["runtime"] == "demo":
        lines += [f"> {DEMO_NOTE}", ""]
    elif summary["runtime"] == "replay":
        lines += [f"> {REPLAY_NOTE}", ""]
    lines += [
        "| set | version | status | items | gate | value | threshold | result |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for r in results:
        if not r.gates:
            lines.append(
                f"| {r.set} | {r.version or '–'} | {r.status} | {r.n_items} | – | – | – | {r.reason or ''} |"
            )
        for g in r.gates:
            lines.append(
                f"| {r.set} | {r.version} | {r.status} | {r.n_items} | {g['metric']} | {_fmt(g['value'])} | "
                f"{g['op']} {g['threshold']} | {_status_badge(g)} |"
            )
    if summary.get("regressions"):
        lines += ["", "## Regressions against the baseline", ""]
        for reg in summary["regressions"]:
            lines.append(f"- {reg['set']} `{reg['metric']}`: {reg['baseline']} → {reg['current']}")
    if summary.get("baseline_not_compared"):
        lines += ["", "## Not compared with the baseline (warnings)", ""]
        for nc in summary["baseline_not_compared"]:
            what = f"{nc['set']} `{nc['metric']}`" if nc.get("metric") else nc["set"]
            detail = (
                f" ({nc['baseline']} → {nc['current']})"
                if "baseline" in nc
                else (f": {json.dumps(nc['differs'], ensure_ascii=False)}" if nc.get("differs") else "")
            )
            lines.append(f"- {what}: {nc['reason']}{detail}")
    for r in results:
        lines += ["", f"## {r.set}", ""]
        if r.set in BASELINE_ONLY_SETS:
            lines += ["> baseline only — no gate (plan §5.14 先只记录基线)", ""]
        if r.status == "skipped":
            lines.append(f"skipped: {r.reason}")
            continue
        if r.status == "error":
            lines += [f"**error**: {r.reason}", ""]
        for note in r.notes:
            lines += [f"> Note: {note}", ""]
        lines.append(
            f"duration {r.duration_s:.1f} s; LLM calls {r.llm_calls}; LLM cost {_fmt(r.llm_cost_usd)} USD"
            + (f"; failed {r.run_unit} {r.run_errors}/{r.run_units}" if r.run_units else "")
        )
        lines.append("")
        scalar = {k: v for k, v in r.metrics.items() if not isinstance(v, dict | list)}
        for k, v in scalar.items():
            lines.append(f"- {k}: {_fmt(v)}")
        for k, v in r.metrics.items():
            if isinstance(v, dict | list):
                lines.append(f"- {k}: `{json.dumps(v, ensure_ascii=False)}`")
        if r.failures:
            lines += ["", f"### Items the system got wrong ({len(r.failures)})", ""]
            for f in r.failures:
                lines.append(
                    f"- `{f.get('id')}`: {json.dumps({k: v for k, v in f.items() if k != 'id'}, ensure_ascii=False)}"
                )
    lines.append("")
    return "\n".join(lines)


def write_report(
    run_dir: Path,
    results: Sequence[SetResult],
    *,
    started: str,
    runtime: str,
    literature_mode: str,
    privacy: str,
    limit: int | None,
    regressions: list[dict[str, Any]] | None = None,
    not_compared: list[dict[str, Any]] | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    failed = [r.set for r in results if r.gate_failed]
    errors = [r.set for r in results if r.status == "error"]
    overall = "fail" if failed or regressions or errors else "pass"
    summary: dict[str, Any] = {
        "started": started,
        "runtime": runtime,
        "literature_mode": literature_mode,
        "privacy": privacy,
        "limit": limit,
        "overall": overall,
        "failed_sets": failed,
        "error_sets": errors,
        "regressions": regressions or [],
        "baseline_not_compared": not_compared or [],
        "sets": [
            set_summary(r, literature_mode=literature_mode, privacy=privacy, limit=limit) for r in results
        ],
        **(extra or {}),
    }
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    for r in results:
        (run_dir / f"{r.set}.json").write_text(r.model_dump_json(indent=2), encoding="utf-8")
    (run_dir / "summary.md").write_text(render_markdown(summary, results), encoding="utf-8")
    return summary
