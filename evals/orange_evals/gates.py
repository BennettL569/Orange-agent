"""Initial gates of plan §5.14 ("初始门槛（M0 之后校准）") and the regression-gate comparison.

The thresholds are copied verbatim from the plan table; recalibrate them after M0 by editing
:data:`GATES` (and the README table) in one reviewed change.

score-stability: §5.14 scores the same point "换措辞、换模型分别评分" and M0 P0-1 ③ states the
criterion per point ("同一个点换 3 种措辞重评，N 分的标准差 ≤ 0.7"). So each half is gated on the
**worst card** (``max_std_*`` for the wording, ``max_model_std_*`` for the model), not on the mean
over cards: averaging would let one unstable point through.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

__all__ = [
    "BASELINE_ONLY_SETS",
    "GATES",
    "LITERATURE_SETS",
    "Gate",
    "GateResult",
    "compare_to_baseline",
    "evaluate_gates",
]

Op = Literal[">=", "<="]

#: Sets that query the literature APIs (their results depend on the literature mode and privacy).
LITERATURE_SETS = frozenset({"citation-fake", "novelty-prior", "novelty-fresh"})

#: Sets the plan says to record as a baseline only ("先只记录基线"): no Gate, never blocking. Their
#: summary entry carries ``baseline_only: true`` and the report says so.
BASELINE_ONLY_SETS = frozenset({"venue-tier", "cite-support"})


@dataclass(frozen=True)
class Gate:
    set: str
    metric: str
    op: Op
    threshold: float
    plan_text: str
    needs_llm: bool
    """The metric depends on model output: under the DEMO runtime it is informational only."""

    def check(self, value: float | None) -> bool | None:
        if value is None:
            return None
        return value >= self.threshold if self.op == ">=" else value <= self.threshold

    def better(self, a: float, b: float) -> bool:
        """``a`` is strictly better than ``b`` for this metric."""
        return a > b if self.op == ">=" else a < b

    def enforced(self, runtime: str) -> bool:
        """Enforced under ``runtime``: rule-based gates always, LLM gates only with real models."""
        return not (self.needs_llm and runtime == "demo")


GATES: tuple[Gate, ...] = (
    Gate("review-rule", "rule_accuracy", ">=", 1.0, "推理复核规则 100%", needs_llm=False),
    Gate("review-rule", "defects_lost", "<=", 0.0, "缺陷条目丢失 = 0", needs_llm=False),
    Gate("novelty-prior", "recall_at_10", ">=", 0.8, "recall@10 ≥ 0.8", needs_llm=False),
    Gate("novelty-fresh", "false_refutation_rate", "<=", 0.2, "误否定率 ≤ 0.2", needs_llm=True),
    Gate("citation-fake", "detection_rate", ">=", 1.0, "检出 100%", needs_llm=False),
    Gate("citation-fake", "false_reject_rate", "<=", 0.02, "误拒 ≤ 2%", needs_llm=False),
    Gate("ask-or-not", "ask_recall", ">=", 0.9, "召回率 ≥ 0.9", needs_llm=True),
    Gate("score-stability", "max_std_N", "<=", 0.7, "N 的标准差 ≤ 0.7（每个点，换措辞）", needs_llm=True),
    Gate("score-stability", "max_std_F", "<=", 0.7, "F 的标准差 ≤ 0.7（每个点，换措辞）", needs_llm=True),
    Gate(
        "score-stability", "max_model_std_N", "<=", 0.7, "N 的标准差 ≤ 0.7（每个点，换模型）", needs_llm=True
    ),
    Gate(
        "score-stability", "max_model_std_F", "<=", 0.7, "F 的标准差 ≤ 0.7（每个点，换模型）", needs_llm=True
    ),
    # rule-based: what a section may contain is decided by the writing job's deterministic checks
    # (lint-numbers against the ledger), not by the model, so the gate is enforced under demo too
    Gate("provenance", "unsourced_numbers", "<=", 0.0, "没有来源的数字个数 = 0", needs_llm=False),
    # the same count after the review job revised the paper (its revisions go through the same gates)
    Gate(
        "provenance-review",
        "unsourced_numbers",
        "<=",
        0.0,
        "没有来源的数字个数 = 0（审稿修改后）",
        needs_llm=False,
    ),
)
#: venue-tier is "先只记录基线" (baseline only) in the plan: no Gate (see BASELINE_ONLY_SETS); its
#: metrics are recorded and shown, never enforced and never a regression.


@dataclass(frozen=True)
class GateResult:
    gate: Gate
    value: float | None
    status: Literal["pass", "fail", "info", "n/a"]
    """``info``: computed but not enforced (DEMO runtime for an LLM metric); ``n/a``: not computed."""
    enforced: bool = True
    """An ``n/a`` of an enforced gate fails the run (a gate that cannot be computed is not passed)."""

    @property
    def failed(self) -> bool:
        return self.status == "fail" or (self.status == "n/a" and self.enforced)

    def to_json(self) -> dict[str, Any]:
        return {
            "metric": self.gate.metric,
            "op": self.gate.op,
            "threshold": self.gate.threshold,
            "plan": self.gate.plan_text,
            "value": self.value,
            "status": self.status,
            "enforced": self.enforced,
        }


def evaluate_gates(set_name: str, metrics: Mapping[str, Any], *, runtime: str) -> list[GateResult]:
    out = []
    for gate in GATES:
        if gate.set != set_name:
            continue
        enforced = gate.enforced(runtime)
        value = metrics.get(gate.metric)
        value = float(value) if isinstance(value, int | float) and not isinstance(value, bool) else None
        if value is None:
            out.append(GateResult(gate, None, "n/a", enforced))
        elif not enforced:
            out.append(GateResult(gate, value, "info", enforced))
        else:
            out.append(GateResult(gate, value, "pass" if gate.check(value) else "fail", enforced))
    return out


# --------------------------------------------------------------------------------------------
# regression comparison
# --------------------------------------------------------------------------------------------


def _meta(summary: Mapping[str, Any], s: Mapping[str, Any]) -> dict[str, Any]:
    """What a set's numbers depend on besides the system under test. Summaries written before these
    fields existed per set fall back to the run-level values."""
    meta: dict[str, Any] = {
        "version": s.get("version"),
        "n_items": s.get("n_items"),
        "items_digest": s.get("items_digest"),
    }
    if s.get("set") in LITERATURE_SETS:
        lit = s.get("literature_mode", summary.get("literature_mode"))
        meta["literature_mode"] = "live" if lit == "record" else lit  # recording is a live run
        if lit == "record-missing":
            meta["literature_mode"] = "replay"  # mostly the recording; the rest was added to it
        meta["privacy"] = s.get("privacy", summary.get("privacy"))
        if meta["literature_mode"] == "replay":
            # which recording a replay measured (see _differences: compared unless the new recording's
            # header says it replaces the baseline's)
            meta["fixture_digest"] = s.get("fixture_digest")
    return meta


def _acknowledged(s: Mapping[str, Any]) -> dict[str, str]:
    """Recording digest → reason, for the recordings a set's fixture says it replaces (the fixture
    header's ``replaces``, copied into the set summary as ``fixture_replaces``)."""
    value = s.get("fixture_replaces")
    return {str(k): str(v) for k, v in value.items()} if isinstance(value, Mapping) else {}


def _differences(
    cur: dict[str, Any], base: dict[str, Any], acknowledged: Mapping[str, str] | None = None
) -> dict[str, dict[str, Any]]:
    out = {}
    for key in cur:
        if key in ("items_digest", "fixture_digest") and not (cur[key] and base.get(key)):
            continue  # an older summary without the digest: compared on the other fields
        if key == "fixture_digest" and base.get(key) not in (acknowledged or {}):
            # a re-recording is compared like any other change (plan §5.14: worse than main blocks)
            # unless the new fixture's header names the baseline's recording as the one it replaces
            continue
        if cur.get(key) != base.get(key):
            out[key] = {"baseline": base.get(key), "current": cur.get(key)}
    return out


def _runtime(summary: Mapping[str, Any], s: Mapping[str, Any]) -> str | None:
    value = s.get("runtime") or summary.get("runtime")
    return str(value) if value else None


def compare_to_baseline(
    current: Mapping[str, Any], baseline: Mapping[str, Any], *, tolerance: float = 0.0
) -> dict[str, list[dict[str, Any]]]:
    """Compare ``current`` with ``baseline`` (two ``summary.json`` reports).

    ``regressions``: every gated metric of a set present in both whose value got worse by more than
    ``tolerance`` — the run fails when this list is not empty.

    ``not_compared`` (warnings, never a failure): sets whose numbers are not comparable — another
    gold-set version, another item sample (``--limit``), another literature mode or privacy, a replay
    of a re-recorded fixture **whose header acknowledges it** (``replaces``: the digest of the
    baseline's recording → why; an unacknowledged re-recording, or a summary without a digest, is
    compared) — and LLM-dependent gates when either run used the DEMO runtime (scripted outputs: a
    change there is a plumbing change, not a quality regression)."""
    regressions: list[dict[str, Any]] = []
    not_compared: list[dict[str, Any]] = []
    cur_sets = {s["set"]: s for s in current.get("sets", [])}
    base_sets = {s["set"]: s for s in baseline.get("sets", [])}
    for name, cur in cur_sets.items():
        base = base_sets.get(name)
        if base is None or cur.get("status") != "ok" or base.get("status") != "ok":
            continue
        acknowledged = _acknowledged(cur)
        differs = _differences(_meta(current, cur), _meta(baseline, base), acknowledged)
        if differs:
            entry: dict[str, Any] = {"set": name, "reason": "not comparable", "differs": differs}
            if "fixture_digest" in differs:
                entry["rerecorded"] = acknowledged[differs["fixture_digest"]["baseline"]]
            not_compared.append(entry)
            continue
        rt_cur, rt_base = _runtime(current, cur), _runtime(baseline, base)
        demo = "demo" in (rt_cur, rt_base)
        for gate in GATES:
            if gate.set != name:
                continue
            a, b = cur.get("metrics", {}).get(gate.metric), base.get("metrics", {}).get(gate.metric)
            if not isinstance(a, int | float) or not isinstance(b, int | float):
                continue
            worse = (b - a) if gate.op == ">=" else (a - b)
            if gate.needs_llm and (demo or rt_cur != rt_base):
                if worse > tolerance:
                    not_compared.append(
                        {
                            "set": name,
                            "metric": gate.metric,
                            "reason": "LLM metric under the demo runtime (plumbing only)"
                            if demo
                            else "LLM metric from different runtimes",
                            "baseline": b,
                            "current": a,
                        }
                    )
                continue
            if worse > tolerance:
                regressions.append(
                    {
                        "set": name,
                        "metric": gate.metric,
                        "baseline": b,
                        "current": a,
                        "worse_by": round(worse, 6),
                    }
                )
    return {"regressions": regressions, "not_compared": not_compared}
