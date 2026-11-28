"""OFFLINE citation-fake run: orange_core's ``LiteratureService.verify_reference`` against the recorded
API responses (evals/fixtures/http/citation-fake.keywords_only.jsonl), asserting the plan §5.14 gate
(fake-citation detection 100 %, real-citation false reject <= 2 %).

A failure of the gate is a finding about orange_core's citation gate, not about the data: the labels
were checked against the registries when the set was written (see the ``checked`` field). **Do not
edit the gold set to make it pass.**

Findings that are already reported to the orange_core literature owners are listed in
:data:`KNOWN_ORANGE_CORE_FINDINGS`. While exactly those items fail, the gate test is reported as
``xfail`` with the precise failing items (so the shared test suite stays green); any *other* failing
item fails the run. When orange_core fixes a finding the gate test simply passes again; delete the
entry then (a stale entry only emits a warning). This allowlist is a deliberate deviation from
"assert the gate" (evals/README.md); the absolute state stays visible: the strict gate is
``uv run python evals/run.py citation-fake --offline`` (exit status 1 while the gate fails), and on
GitHub Actions that run writes an ``::error`` annotation per failing absolute gate.

If orange_core starts sending different requests, the replay test below fails with the missing
request keys: re-record with ``uv run python evals/run.py citation-fake --record``.
"""

from __future__ import annotations

import json
import warnings
from pathlib import Path
from typing import Any

import pytest
from orange_evals.datasets import load_set
from orange_evals.gates import evaluate_gates
from orange_evals.literature import fixture_path, open_literature
from orange_evals.runners.citation_fake import check_items, failure_rows, summarize

pytestmark = pytest.mark.skipif(
    not fixture_path("citation-fake").exists(), reason="citation-fake fixture not recorded"
)

#: item id -> the orange_core behaviour behind the failure (details: evals/README.md, "v0 baseline").
KNOWN_ORANGE_CORE_FINDINGS: dict[str, str] = {
    "cf-fake-033": (
        "near-title fake accepted: 'Deep Residual Learning for Video Recognition' (He, Zhang, Ren, Sun, "
        "2016) matches the CVPR 2016 'Image Recognition' paper with whole-title similarity 0.93 >= "
        "orange_core.literature.matching.TITLE_THRESHOLD (0.9); one substituted content word in a "
        "short title is not detected"
    ),
    "cf-real-018": (
        "real reference rejected with year_mismatch: Kennedy & Eberhart, 'Particle swarm "
        "optimization', ICNN'95, doi:10.1109/ICNN.1995.488968 -- Crossref has no issued date "
        "(date-parts [[null]], event/container 'ICNN'95'), OpenAlex publication_year is 2002 "
        "(IEEE Xplore digitisation), so the +-1 year rule rejects the correct 1995"
    ),
}


@pytest.fixture(scope="module")
def offline_run(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    import asyncio

    ds = load_set("citation-fake")
    items = list(ds.items)

    async def go() -> dict[str, Any]:
        lit = open_literature("citation-fake", "replay", scratch=tmp_path_factory.mktemp("cf"))
        try:
            rows = await check_items(lit.service, items)
        finally:
            await lit.aclose()
        return {"rows": rows, "misses": lit.misses, "items": items}

    return asyncio.run(go())


def _failures(offline_run: dict[str, Any]) -> list[dict[str, Any]]:
    return failure_rows(offline_run["rows"], offline_run["items"])


def test_offline_replay_is_complete(offline_run: dict[str, Any]) -> None:
    """Every request orange_core makes is in the recording (no network, no gaps)."""
    assert offline_run["misses"] == [], (
        "orange_core made requests that are not in the fixture; re-record with "
        "'uv run python evals/run.py citation-fake --record':\n" + "\n".join(offline_run["misses"][:20])
    )
    assert not [r["id"] for r in offline_run["rows"] if r["inconclusive"]]


def test_no_citation_gate_failures_beyond_known_findings(offline_run: dict[str, Any]) -> None:
    """A real reference rejected or a fake accepted that is not a known finding is a regression of
    orange_core's citation gate (hard failure, with the precise items)."""
    new = [f for f in _failures(offline_run) if f["id"] not in KNOWN_ORANGE_CORE_FINDINGS]
    assert not new, "citation gate regressions (orange_core):\n" + "\n".join(
        json.dumps(f, ensure_ascii=False) for f in new
    )


def test_citation_gate_meets_plan_thresholds(offline_run: dict[str, Any]) -> None:
    rows = offline_run["rows"]
    metrics = summarize(rows)
    gates = {g.gate.metric: g for g in evaluate_gates("citation-fake", metrics, runtime="real")}
    failures = _failures(offline_run)
    assert metrics["n_real"] >= 20 and metrics["n_fake"] >= 20
    gate_ok = gates["detection_rate"].status == "pass" and gates["false_reject_rate"].status == "pass"
    failing_ids = {f["id"] for f in failures}
    stale = sorted(set(KNOWN_ORANGE_CORE_FINDINGS) - failing_ids)
    if stale:
        warnings.warn(
            f"known orange_core findings no longer reproduce (fixed?): {stale}; remove them from "
            "KNOWN_ORANGE_CORE_FINDINGS",
            stacklevel=1,
        )
    message = (
        f"plan §5.14 citation gate not met: detection_rate={metrics['detection_rate']:.4f} (needs 1.0), "
        f"false_reject_rate={metrics['false_reject_rate']:.4f} (needs <= 0.02).\n"
        "Items orange_core got wrong:\n" + "\n".join(json.dumps(f, ensure_ascii=False) for f in failures)
    )
    if not gate_ok and failing_ids <= set(KNOWN_ORANGE_CORE_FINDINGS):
        pytest.xfail("known orange_core findings: " + message)
    assert gate_ok, message


def test_offline_run_is_deterministic(offline_run: dict[str, Any], tmp_path: Path) -> None:
    import asyncio

    items = offline_run["items"][:5] + offline_run["items"][-5:]

    async def again() -> list[dict[str, Any]]:
        lit = open_literature("citation-fake", "replay", scratch=tmp_path)
        try:
            return await check_items(lit.service, items)
        finally:
            await lit.aclose()

    first = {r["id"]: (r["verified"], tuple(r["blocking"])) for r in offline_run["rows"]}
    for r in asyncio.run(again()):
        assert first[r["id"]] == (r["verified"], tuple(r["blocking"]))


def test_known_findings_name_real_items() -> None:
    ids = {it.id for it in load_set("citation-fake").items}
    assert set(KNOWN_ORANGE_CORE_FINDINGS) <= ids
