#!/usr/bin/env python3
"""Decision of the §5.14 regression gate (ci.yml job ``eval-gate``). Stdlib only.

    python3 .github/scripts/eval_gate.py --pr PR_SUMMARY_JSON [--base BASE_SUMMARY_JSON] [--harness-exit N]
    python3 .github/scripts/eval_gate.py --self-test

Plan §5.14 blocks a PR whose eval results are *worse than main*. ``evals/run.py`` exits 1 for any
failing gate or erroring set, including ones that fail on main just the same (gold sets that don't
exist yet, a threshold main doesn't meet). So the job ignores that exit code and decides here, from
the two ``summary.json`` files (PR and base commit):

Blocking (exit 1):
  * a regression reported by the harness (``regressions``: a gated metric worse than on the base);
  * a gate that passed on the base and fails, or can no longer be computed, on the PR;
  * a set that ran on the base (status ``ok``) and errors on the PR or is gone;
  * no PR summary although the base produced one (the PR broke the harness).
Reported, not enforced (warnings): gates or sets that fail/error on the base too, new sets or gates,
skipped sets, everything the harness could not compare with the base (``baseline_not_compared``:
another gold-set version, item sample or literature mode, and LLM-judged metrics that got worse under
the demo runtime), and everything when there is no baseline to compare with.

Under the demo runtime the LLM-judged metrics are never compared, so this gate does not evaluate a
prompt change; the job summary says so.

Writes a Markdown section to ``$GITHUB_STEP_SUMMARY`` (when set) and GitHub annotations to stdout.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class Decision:
    blocking: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.blocking


def _load(path: str | None) -> dict[str, Any] | None:
    if not path:
        return None
    p = Path(path)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def _fmt(v: Any) -> str:
    return f"{v:.3f}" if isinstance(v, float) else str(v)


DEMO_NOTE = (
    "Demo runtime: the LLM-judged metrics (novelty-fresh, ask-or-not, score-stability) are scripted, "
    "reported as `info` and never compared with the base, so **a prompt change is not evaluated by this "
    "gate**; only the rule-based gates and the harness plumbing are. Measure prompts with a real-model run "
    "(evals-weekly.yml dispatched on the branch, or by hand: evals/README.md, regression gate)."
)


def not_compared_text(nc: dict[str, Any]) -> str:
    """One ``baseline_not_compared`` entry of ``summary.json`` as a warning line."""
    name, reason = nc.get("set"), nc.get("reason") or "not compared"
    if nc.get("metric"):
        what = f"{name} `{nc.get('metric')}`"
        if "baseline" in nc or "current" in nc:
            what += f" {_fmt(nc.get('baseline'))} -> {_fmt(nc.get('current'))}"
        return f"not compared with the base: {what}: {reason}"
    differs = nc.get("differs")
    detail = ""
    if isinstance(differs, dict) and differs:
        parts = []
        for key, diff in differs.items():
            if isinstance(diff, dict):
                parts.append(f"{key} {_fmt(diff.get('baseline'))} -> {_fmt(diff.get('current'))}")
            else:
                parts.append(str(key))
        detail = " (" + "; ".join(parts) + ")"
    return f"not compared with the base: set {name}: {reason}{detail}"


def decide(
    pr: dict[str, Any] | None, base: dict[str, Any] | None, harness_exit: int | None = None
) -> Decision:
    d = Decision()
    if pr is None:
        msg = "the PR's eval run produced no summary.json"
        if harness_exit not in (None, 0):
            msg += f" (evals/run.py exited {harness_exit})"
        if base is not None:
            d.blocking.append(msg + " although the base commit's run did: the PR broke the eval harness")
        else:
            d.warnings.append(msg + "; there is no baseline either, so nothing is enforced")
        return d
    if base is None:
        d.notes.append(
            "No baseline (the base commit has no eval harness or its run produced no summary.json): "
            "failures below are reported, not enforced."
        )

    if pr.get("runtime") == "demo":
        d.notes.append(DEMO_NOTE)

    for reg in pr.get("regressions") or []:
        d.blocking.append(
            f"regression: {reg.get('set')} `{reg.get('metric')}` {_fmt(reg.get('baseline'))} -> "
            f"{_fmt(reg.get('current'))} (worse than the base commit)"
        )
    for nc in pr.get("baseline_not_compared") or []:
        if isinstance(nc, dict):
            d.warnings.append(not_compared_text(nc))

    base_sets = {s.get("set"): s for s in (base or {}).get("sets") or []}
    pr_sets = {s.get("set"): s for s in pr.get("sets") or []}
    for name, cur in pr_sets.items():
        prev = base_sets.get(name)
        status, reason = cur.get("status"), cur.get("reason") or ""
        prev_status = prev.get("status") if prev else None
        if status == "error":
            if prev_status == "ok":
                d.blocking.append(f"set {name} ran on the base but errors on the PR: {reason}")
            else:
                why = "errors on the base too" if prev else "new set or no baseline"
                d.warnings.append(f"set {name} errors ({why}): {reason}")
            continue
        if status == "skipped":
            d.notes.append(f"set {name} skipped: {reason}")
            continue
        prev_gates = {g.get("metric"): g for g in (prev or {}).get("gates") or []}
        cur_gates = {g.get("metric"): g for g in cur.get("gates") or []}
        for metric, g in cur_gates.items():
            gs = g.get("status")
            if gs not in ("fail", "n/a"):
                continue
            pg = prev_gates.get(metric)
            what = (
                f"{name} `{metric}` = {_fmt(g.get('value'))} (gate {g.get('op')} {_fmt(g.get('threshold'))})"
                if gs == "fail"
                else f"{name} `{metric}` could not be computed"
            )
            if pg is not None and pg.get("status") == "pass":
                d.blocking.append(f"gate {what}: passed on the base ({_fmt(pg.get('value'))})")
            elif gs == "fail":
                why = "fails on the base too" if pg is not None else "new gate or no baseline"
                d.warnings.append(f"gate {what} ({why})")
        for metric, pg in prev_gates.items():
            if metric not in cur_gates and pg.get("status") == "pass":
                d.blocking.append(f"gate {name} `{metric}` passed on the base and is no longer evaluated")
    for name, prev in base_sets.items():
        if name not in pr_sets and prev.get("status") == "ok":
            d.blocking.append(f"set {name} ran on the base and is missing from the PR's run")
    return d


def render(d: Decision) -> str:
    verdict = "PASS" if d.ok else "FAIL"
    lines = [f"### Regression gate (§5.14): {verdict}", ""]
    lines.append(
        "Blocks only what got worse than the base commit (plan §5.14); failures that main has too, and "
        "results the harness could not compare with the base, are listed as warnings."
    )
    lines.append("")
    for title, items in (
        ("Blocking", d.blocking),
        ("Warnings (not enforced)", d.warnings),
        ("Notes", d.notes),
    ):
        if items:
            lines += [f"**{title}**", ""] + [f"- {i}" for i in items] + [""]
    if not (d.blocking or d.warnings or d.notes):
        lines += ["Every gate passes and nothing regressed.", ""]
    return "\n".join(lines) + "\n"


def _gh_escape(text: str) -> str:
    return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def self_test() -> int:
    def run(sets: list[dict[str, Any]], regressions: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        return {"sets": sets, "regressions": regressions or []}

    def ok(name: str, *gates: tuple[str, str, float]) -> dict[str, Any]:
        return {
            "set": name,
            "status": "ok",
            "gates": [
                {"metric": m, "status": s, "value": v, "op": ">=", "threshold": 1.0} for m, s, v in gates
            ],
        }

    def err(name: str) -> dict[str, Any]:
        return {"set": name, "status": "error", "reason": "gold set not found", "gates": []}

    # A base with one failing gate and sets that error: an unchanged PR must pass.
    main = run(
        [
            ok("citation-fake", ("detection_rate", "fail", 0.97), ("false_reject_rate", "pass", 0.01)),
            err("novelty-prior"),
            err("provenance"),
        ]
    )
    cases: list[tuple[str, Decision, bool]] = [
        ("same failures as base", decide(main, main, 1), True),
        ("no baseline: report only", decide(main, None, 1), True),
        ("no PR summary, no baseline", decide(None, None, 2), True),
        ("no PR summary, base has one", decide(None, main, 2), False),
        (
            "harness regression",
            decide(
                run(
                    main["sets"],
                    [
                        {
                            "set": "citation-fake",
                            "metric": "false_reject_rate",
                            "baseline": 0.01,
                            "current": 0.02,
                        }
                    ],
                ),
                main,
                1,
            ),
            False,
        ),
        (
            "gate passed on base, fails on PR",
            decide(
                run(
                    [
                        ok(
                            "citation-fake",
                            ("detection_rate", "fail", 0.97),
                            ("false_reject_rate", "fail", 0.05),
                        ),
                        err("novelty-prior"),
                        err("provenance"),
                    ]
                ),
                main,
                1,
            ),
            False,
        ),
        (
            "set ran on base, errors on PR",
            decide(run([err("citation-fake"), err("novelty-prior"), err("provenance")]), main, 1),
            False,
        ),
        (
            "set ran on base, missing on PR",
            decide(run([err("novelty-prior"), err("provenance")]), main, 1),
            False,
        ),
        (
            "gate passed on base, n/a on PR",
            decide(
                run(
                    [
                        ok(
                            "citation-fake",
                            ("detection_rate", "fail", 0.97),
                            ("false_reject_rate", "n/a", 0.0),
                        ),
                        err("novelty-prior"),
                        err("provenance"),
                    ]
                ),
                main,
                1,
            ),
            False,
        ),
        (
            "new set added with a failing gate",
            decide(run([*main["sets"], ok("ask-or-not", ("ask_recall", "fail", 0.5))]), main, 1),
            True,
        ),
        (
            "base failure fixed by the PR",
            decide(
                run(
                    [
                        ok(
                            "citation-fake",
                            ("detection_rate", "pass", 1.0),
                            ("false_reject_rate", "pass", 0.01),
                        ),
                        err("novelty-prior"),
                        err("provenance"),
                    ]
                ),
                main,
                0,
            ),
            True,
        ),
    ]
    # baseline_not_compared entries (gates.compare_to_baseline) are warnings, never blocking.
    not_compared = [
        {
            "set": "ask-or-not",
            "metric": "ask_recall",
            "reason": "LLM metric under the demo runtime (plumbing only)",
            "baseline": 1.0,
            "current": 0.8,
        },
        {
            "set": "citation-fake",
            "reason": "not comparable",
            "differs": {"version": {"baseline": "v0", "current": "v1"}},
        },
    ]
    nc_run = {**main, "runtime": "demo", "baseline_not_compared": not_compared}
    nc_dec = decide(nc_run, main, 1)
    cases.append(("not-compared entries do not block", nc_dec, True))
    checks: list[tuple[str, bool]] = [
        (
            "metric entry shown as a warning",
            any(
                "ask-or-not `ask_recall` 1.000 -> 0.800" in w and "demo runtime" in w for w in nc_dec.warnings
            ),
        ),
        (
            "set entry shown as a warning with what differs",
            any("set citation-fake" in w and "version v0 -> v1" in w for w in nc_dec.warnings),
        ),
        ("demo run says prompts are not evaluated", any("not evaluated" in n for n in nc_dec.notes)),
        ("non-demo run has no demo note", not any("not evaluated" in n for n in decide(main, main, 1).notes)),
        ("render lists the warnings", "not compared with the base" in render(nc_dec)),
    ]
    failed = [name for name, dec, want in cases if dec.ok != want]
    failed += [name for name, passed in checks if not passed]
    for name in failed:
        print(f"FAIL {name}")
    total = len(cases) + len(checks)
    print(f"eval_gate self-test: {total - len(failed)}/{total} passed")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--pr", help="summary.json of the PR's eval run")
    ap.add_argument("--base", help="summary.json of the base commit's eval run (optional)")
    ap.add_argument("--harness-exit", type=int, default=None, help="exit status of evals/run.py on the PR")
    ap.add_argument("--self-test", action="store_true")
    ns = ap.parse_args(argv)
    if ns.self_test:
        return self_test()

    d = decide(_load(ns.pr), _load(ns.base), ns.harness_exit)
    text = render(d)
    print(text)
    if os.environ.get("GITHUB_ACTIONS") == "true":
        for item in d.blocking:
            print(f"::error title=Regression gate::{_gh_escape(item)}")
        for item in d.warnings:
            print(f"::warning title=Regression gate (not enforced)::{_gh_escape(item)}")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(text)
    return 0 if d.ok else 1


if __name__ == "__main__":
    sys.exit(main())
