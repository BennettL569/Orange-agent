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
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: The one authoritative gated-path list (plan §5.14 回归门禁): a PR touching any of these runs the
#: eval gate. Prompt text lives in content/prompts and inline in Python (explore/, venues/assess.py,
#: orange_runtime chat/runtime, the server's orchestrator instructions); explore/, literature/ and
#: questions/ are what the gold sets measure. Kept here (not in ci.yml) so ci.yml and evals-pr.yml
#: classify identically. A new place for inline prompt text must be added here.
_CORE = "packages/orange-core/src/orange_core"
GATED_PATTERNS = (
    r"^(content/(prompts|skills|catalog|kb-venues)/"
    rf"|{_CORE}/(prompts\.py|points/scoring\.py|models/(presets|roles|routing|catalog)\.py)"
    rf"|{_CORE}/(explore|literature|questions)/|{_CORE}/venues/assess\.py"
    r"|packages/orange-runtime/src/orange_runtime/(chat|runtime)\.py"
    r"|packages/orange-server/src/orange_server/routes/chat\.py"
    r"|evals/|\.github/scripts/eval_gate\.py|\.github/scripts/evals_weekly\.py"
    r"|\.github/workflows/ci\.yml|\.github/workflows/evals-pr\.yml)"
)
GATED_RE = re.compile(GATED_PATTERNS)
#: Paths that match GATED_PATTERNS but must NOT start a paid run: the monthly blind-review records
#: (evals/human/<YYYY-MM>.jsonl) are committed every month and nothing measures them.
UNGATED_PATTERNS = (r"^evals/human/",)
UNGATED_RE = re.compile("|".join(UNGATED_PATTERNS))


def is_gated(path: str) -> bool:
    """Whether a changed file is in the gated-path list (and not explicitly excluded)."""
    return bool(GATED_RE.search(path)) and not UNGATED_RE.search(path)


def gated_files(files: list[str]) -> list[str]:
    return [f for f in files if is_gated(f)]


def changed_since(base_sha: str) -> list[str]:
    """The gated files of ``git diff --name-only BASE...HEAD`` (the PR's changes against its base)."""
    proc = subprocess.run(
        ["git", "diff", "--name-only", f"{base_sha}...HEAD"],
        capture_output=True,
        text=True,
        check=True,
    )
    return gated_files([line for line in proc.stdout.splitlines() if line.strip()])


def cmd_changed_since(base_sha: str) -> int:
    """Classify the PR's changes: print the gated files, write ``gated`` to $GITHUB_OUTPUT and the same
    step-summary text ci.yml used before this list moved here."""
    files = changed_since(base_sha)
    gated = bool(files)
    out = os.environ.get("GITHUB_OUTPUT")
    line = f"gated={'true' if gated else 'false'}"
    if out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    else:
        print(f"output {line}")
    if gated:
        print("\n".join(files))
        text = "### Regression gate: gated files changed\n\n```\n" + "\n".join(files) + "\n```\n"
    else:
        text = "Regression gate: no prompt / skill / scoring / model-default change; nothing to evaluate.\n"
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(text)
    return 0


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
    "(evals-pr.yml on the PR, evals-weekly.yml dispatched on the branch, or by hand: evals/README.md, "
    "regression gate)."
)

REAL_NOTE = (
    "Real runtime: the LLM-judged metrics are measured with the configured models. A gate that passed on "
    "the base and fails on the PR blocks **only when the harness also lists it as a regression** (worse by "
    "more than the tolerance); a flip within the tolerance is sampling noise (a warning, not enforced). "
    "Whether model-default changes are measured depends on the config: pinned routing does not measure "
    "them, Orange's defaults do (evals-pr.yml)."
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
    pr: dict[str, Any] | None,
    base: dict[str, Any] | None,
    harness_exit: int | None = None,
    *,
    tolerance: float = 0.0,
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

    real = pr.get("runtime") == "real"
    if pr.get("runtime") == "demo":
        d.notes.append(DEMO_NOTE)
    elif real:
        d.notes.append(REAL_NOTE)
    regression_keys = {(r.get("set"), r.get("metric")) for r in pr.get("regressions") or []}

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
                if real and (name, metric) not in regression_keys:
                    # the harness did not flag it as a regression: the flip is within the tolerance
                    d.warnings.append(
                        f"gate {what}: passed on the base ({_fmt(pg.get('value'))}); within tolerance "
                        f"({tolerance:g}), sampling noise — not a harness regression"
                    )
                elif real:
                    pass  # already blocked above as a harness regression
                else:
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


def render(
    d: Decision,
    *,
    pr: dict[str, Any] | None = None,
    base: dict[str, Any] | None = None,
    tolerance: float | None = None,
    limit: int | None = None,
) -> str:
    verdict = "PASS" if d.ok else "FAIL"
    lines = [f"### Regression gate (§5.14): {verdict}", ""]
    lines.append(
        "Blocks only what got worse than the base commit (plan §5.14); failures that main has too, and "
        "results the harness could not compare with the base, are listed as warnings."
    )
    lines.append("")
    if pr is not None and pr.get("runtime") == "real":
        lines += _render_real(pr, base, tolerance=tolerance, limit=limit)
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


def _render_real(
    pr: dict[str, Any], base: dict[str, Any] | None, *, tolerance: float | None, limit: int | None
) -> list[str]:
    """The real-runtime context: sets, --limit, n items per set, tolerance, LLM calls and cost of both
    runs (the demo note is replaced by REAL_NOTE in the notes)."""
    lim = limit if limit is not None else pr.get("limit")
    tol = tolerance if tolerance is not None else 0.0
    lines = [
        "**Real-model run**",
        "",
        f"- sets: {', '.join(s.get('set', '?') for s in pr.get('sets') or [])}",
        f"- --limit: {lim if lim is not None else 'none'}; tolerance: {tol:g}",
        "",
        "| set | n items (base) | n items (PR) | LLM calls (base) | LLM calls (PR) | cost USD (base) | cost USD (PR) |",
        "|---|---|---|---|---|---|---|",
    ]
    base_sets = {s.get("set"): s for s in (base or {}).get("sets") or []}
    for s in pr.get("sets") or []:
        b = base_sets.get(s.get("set"), {})
        lines.append(
            f"| {s.get('set')} | {b.get('n_items', '–')} | {s.get('n_items', '–')} | "
            f"{b.get('llm_calls', '–')} | {s.get('llm_calls', '–')} | "
            f"{_fmt(b.get('llm_cost_usd'))} | {_fmt(s.get('llm_cost_usd'))} |"
        )
    lines.append("")
    return lines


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

    # --- the authoritative gated-path classification
    def real_set(name: str, metric: str, status: str, value: float) -> dict[str, Any]:
        return {
            "set": name,
            "status": "ok",
            "runtime": "real",
            "n_items": 8,
            "llm_calls": 10,
            "llm_cost_usd": 0.1,
            "gates": [{"metric": metric, "status": status, "value": value, "op": ">=", "threshold": 0.9}],
        }

    real_base = {"runtime": "real", "limit": 8, "sets": [real_set("ask-or-not", "ask_recall", "pass", 1.0)]}
    # a pass->fail flip the harness did NOT flag as a regression: within tolerance -> warning, not blocking
    within = {
        "runtime": "real",
        "limit": 8,
        "regressions": [],
        "sets": [real_set("ask-or-not", "ask_recall", "fail", 0.875)],
    }
    within_dec = decide(within, real_base, 1, tolerance=0.15)
    cases.append(("real: within-tolerance flip does not block", within_dec, True))
    # an LLM metric worse by more than the tolerance: the harness lists it as a regression -> blocks
    beyond = {
        "runtime": "real",
        "limit": 8,
        "regressions": [{"set": "ask-or-not", "metric": "ask_recall", "baseline": 1.0, "current": 0.75}],
        "sets": [real_set("ask-or-not", "ask_recall", "fail", 0.75)],
    }
    beyond_dec = decide(beyond, real_base, 1, tolerance=0.1)
    cases.append(("real: regression beyond tolerance blocks", beyond_dec, False))
    # demo behaviour unchanged: a pass->fail flip blocks even with a tolerance set
    demo_base = {"runtime": "demo", "sets": [real_set("ask-or-not", "ask_recall", "pass", 1.0)]}
    demo_pr = {
        "runtime": "demo",
        "regressions": [],
        "sets": [real_set("ask-or-not", "ask_recall", "fail", 0.875)],
    }
    cases.append(
        ("demo: pass->fail still blocks with tolerance", decide(demo_pr, demo_base, 1, tolerance=0.15), False)
    )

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
        # gated-path classification
        ("gated: a prompt file", is_gated("content/prompts/judge.score_v1.md")),
        ("gated: a skill", is_gated("content/skills/academic-writing/SKILL.md")),
        ("gated: scoring.py", is_gated("packages/orange-core/src/orange_core/points/scoring.py")),
        ("gated: a model preset file", is_gated("packages/orange-core/src/orange_core/models/presets.py")),
        ("gated: venues/assess.py", is_gated("packages/orange-core/src/orange_core/venues/assess.py")),
        ("gated: evals/", is_gated("evals/orange_evals/gates.py")),
        ("gated: the budget/preflight helper", is_gated(".github/scripts/evals_weekly.py")),
        ("gated: the PR-gate workflow", is_gated(".github/workflows/evals-pr.yml")),
        ("not gated: an unrelated file", not is_gated("README.md")),
        ("not gated: web UI", not is_gated("web/app/src/main.tsx")),
        ("not gated: a monthly human record", not is_gated("evals/human/2026-12.jsonl")),
        ("not gated: the human records README", not is_gated("evals/human/README.md")),
        # real-runtime note and summary
        ("real run has the REAL note", any("Real runtime" in n for n in within_dec.notes)),
        ("real run has no demo note", not any("not evaluated" in n for n in within_dec.notes)),
        ("within-tolerance flip is a warning", any("within tolerance" in w for w in within_dec.warnings)),
        (
            "real summary shows limit, tolerance and per-set calls/cost",
            "tolerance: 0.15" in render(within_dec, pr=within, base=real_base, tolerance=0.15, limit=8)
            and "LLM calls (PR)" in render(within_dec, pr=within, base=real_base, tolerance=0.15, limit=8),
        ),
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
    ap.add_argument("--tolerance", type=float, default=0.0, help="allowed worsening per gated metric (real)")
    ap.add_argument("--changed-since", metavar="BASE_SHA", help="classify the PR's gated changes and exit")
    ap.add_argument("--self-test", action="store_true")
    ns = ap.parse_args(argv)
    if ns.self_test:
        return self_test()
    if ns.changed_since:
        return cmd_changed_since(ns.changed_since)

    pr, base = _load(ns.pr), _load(ns.base)
    d = decide(pr, base, ns.harness_exit, tolerance=ns.tolerance)
    limit = (pr or {}).get("limit")
    text = render(d, pr=pr, base=base, tolerance=ns.tolerance, limit=limit)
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
