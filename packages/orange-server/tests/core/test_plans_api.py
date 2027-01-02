"""The experiment plan over HTTP: draft, lock, answers, sheet, and what imports and evidence say about it."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from orange_core.clock import FrozenClock, frozen_clock
from orange_core.shared_types import RigorItem

LOCK = datetime(2026, 12, 31, 17, 12, tzinfo=UTC)
HOUR = timedelta(hours=1)
PLAN: dict[str, Any] = {
    "hypothesis": "Sparse attention keeps the accuracy.",
    "metrics": [{"name": "accuracy", "better": "higher"}],
    "baselines": [{"name": "Dense transformer"}],
    "datasets": [{"name": "CIFAR-100"}],
    "seeds": 3,
    "success": "At most 0.5 points below.",
    "stop": "After 40 GPU hours.",
}
YES = {item.value: True for item in RigorItem}


@pytest.fixture
def clock() -> Iterator[FrozenClock]:
    with frozen_clock(LOCK) as clock:
        yield clock


@pytest.fixture
def pid(clock: FrozenClock, ow: Any) -> str:
    return ow.points.add_user_point("Does sparse attention keep accuracy?", method="top-k keys").id


@pytest.fixture
def url(ws_id: str, pid: str) -> str:
    return f"/api/workspaces/{ws_id}/points/{pid}/plan"


def lock(api: Any, url: str, *, plan: dict[str, Any] | None = None, status: int = 200, **body: Any) -> Any:
    view = api.get(url).json()
    seqs = {"draft_seq": view["draft_seq"], "plan_seq": view["plan_seq"]}
    response = api.post(f"{url}/lock", {"plan": plan, **seqs, **body}, headers={"X-Orange-Client": "web"})
    assert response.status_code == status, response.text
    return response.json()


def bring(api: Any, clock: FrozenClock, tmp: Path, url: str, name: str, **fields: Any) -> dict[str, Any]:
    """Import a run that started a day after the lock, two days after the lock."""
    label, seed, value = fields.pop("label", None), fields.pop("seed", 1), fields.pop("value", 0.9)
    folder = tmp / name
    folder.mkdir()
    record = {"seed": seed, "started_at": (LOCK + 24 * HOUR).timestamp(), "exit_code": fields.pop("exit_code", 0)}
    record["labels"] = {"plan": label, "dataset": "cifar100"} if label else {}
    (folder / "run.json").write_text(json.dumps(record), encoding="utf-8")
    (folder / "metrics.json").write_text(json.dumps({fields.pop("metric", "acc"): value}), encoding="utf-8")
    (folder / "stdout.log").write_text(name, encoding="utf-8")
    clock.set(LOCK + 48 * HOUR)
    ws, pid = url.split("/")[3], url.split("/")[5]
    response = api.post(f"/api/workspaces/{ws}/runs:import", {"path": str(folder), "point": pid, **fields})
    assert response.status_code == 201, response.text
    return response.json()


def test_from_an_empty_page_to_a_verdict(api: Any, ow: Any, url: str, pid: str, err: Any) -> None:
    view = api.get(url).json()
    assert view["draft"] is None and view["current"] is None and view["target"] is None
    assert "metrics" in view["missing"] and view["prefill"]["seeds"] == 3

    saved = api.put(url, {"plan": {"metrics": [{"name": "accuracy"}]}, "draft_seq": view["draft_seq"]})
    assert saved.status_code == 200 and "metrics.0.better" in saved.json()["missing"]
    err(api.put(url, {"plan": {}, "draft_seq": view["draft_seq"]}), 409, "conflict")
    refused = err(api.post(f"{url}/lock", {"draft_seq": 0, "plan_seq": 0}), 409, "conflict")
    assert refused["details"]["point_id"] == pid

    view = lock(api, url, plan=PLAN)
    assert view["current"]["version"] == 1 and view["current"]["file"] == "ok" and view["draft"] is None
    assert view["versions"][0]["locked_by"] == "web"  # the client that asked
    assert (ow.workspace.root / view["current"]["path"]).is_file()
    assert view["comparison"]["wanted"] == 6 and view["comparison"]["to_run"]

    judged = api.post(f"{url}/verdict", {"verdict": "unclear", "note": "too few runs"}).json()
    assert judged["verdict"]["verdict"] == "unclear" and judged["verdict"]["version"] == 1
    assert api.post(f"{url}/verdict", {"verdict": None}).json()["verdict"] is None

    # what was said about a run or a metric since the page was read: a lock or an answer from the old page is refused
    old = api.get(url).json()
    answer = {"values": {"accuracy": "not_measured"}, "plan_seq": old["plan_seq"]}
    assert api.post(f"{url}/match", answer).json()["plan_seq"] > old["plan_seq"]
    err(api.post(f"{url}/match", {"values": {"accuracy": None}, "plan_seq": old["plan_seq"]}), 409, "conflict")
    seqs = {"draft_seq": old["draft_seq"], "plan_seq": old["plan_seq"]}
    err(api.post(f"{url}/lock", {"plan": {**PLAN, "seeds": 5}, "reason": "more", **seqs}), 409, "conflict")
    assert api.get(url).json()["current"]["version"] == 1

    dropped = api.put(url, {"plan": {**PLAN, "seeds": 5}, "draft_seq": view["draft_seq"]}).json()
    assert dropped["draft"]["seeds"] == 5
    assert api.put(url, {"plan": None, "draft_seq": dropped["draft_seq"]}).json()["draft"] is None


def test_refusals_say_what_is_wrong(api: Any, ws_id: str, url: str, err: Any) -> None:
    error = err(api.put(url, {"plan": {"seeds": 0, "colour": "red"}, "draft_seq": 0}), 422, "plan.invalid")
    assert {(e["field"], e["code"]) for e in error["details"]["errors"]} == {("seeds", "seeds"), ("colour", "unknown_field")}
    error = err(api.post(f"{url}/lock", {"plan": {}, "draft_seq": 0, "plan_seq": 0}), 422, "plan.incomplete")
    assert error["details"]["missing"][0] == "hypothesis"
    err(api.post(f"{url}/match", {"runs": {"R0001": None}, "plan_seq": 0}), 409, "plan.not_locked")
    err(api.post(f"{url}/verdict", {"verdict": "reached"}), 409, "plan.not_locked")
    err(api.post(f"{url}/verdict", {"verdict": "great"}), 422, "validation_failed")
    err(api.get(f"/api/workspaces/{ws_id}/points/P0099/plan"), 404, "point.not_found")

    lock(api, url, plan=PLAN)
    assert lock(api, url, status=422)["error"]["code"] == "plan.unchanged"
    assert lock(api, url, plan={**PLAN, "seeds": 5}, status=422)["error"]["code"] == "plan.reason_required"
    assert lock(api, url, plan={**PLAN, "seeds": 5}, reason="more seeds")["current"]["version"] == 2
    seq = api.get(url).json()["plan_seq"]
    err(api.get(f"{url}?version=3"), 404, "plan.version_not_found")
    assert api.get(f"{url}?version=1").json()["current"]["plan"]["seeds"] == 3
    err(api.post(f"{url}/match", {"runs": {"R0001": None}, "plan_seq": seq - 1}), 422, "plan.run_unknown")
    err(api.post(f"{url}/match", {"values": {"speed": "not_measured"}, "plan_seq": seq}), 422, "plan.metric_unknown")


def test_archived_points_keep_their_plan(api: Any, ow: Any, url: str, pid: str, err: Any) -> None:
    view = lock(api, url, plan=PLAN)
    ow.points.archive(pid, expected_revision=ow.points.get(pid).revision)
    assert api.get(url).json()["current"]["version"] == 1
    assert view["archived"] is False and api.get(url).json()["archived"] is True
    err(api.put(url, {"plan": {}, "draft_seq": view["draft_seq"]}), 409, "plan.point_archived")


def test_a_read_only_project_shows_the_plan(
    api: Any, ow: Any, url: str, err: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    view = lock(api, url, plan=PLAN)
    before = ow.workspace.events.last_seq
    monkeypatch.setattr(ow.workspace, "read_only", True)
    monkeypatch.setattr(ow.workspace.events, "read_only", True)
    assert api.get(url).json()["current"]["version"] == 1
    assert api.get(f"{url}/export").status_code == 200
    assert ow.workspace.events.last_seq == before
    err(api.put(url, {"plan": {}, "draft_seq": view["draft_seq"]}), 423, "workspace.read_only")


def test_the_sheet_is_a_file(api: Any, url: str) -> None:
    draft = api.get(f"{url}/export?locale=zh-CN")
    assert "草稿" in draft.text and 'filename="P0001-plan-draft.md"' in draft.headers["content-disposition"]
    view = lock(api, url, plan=PLAN)
    sheet = api.get(f"{url}/export")
    assert sheet.headers["content-type"].startswith("text/markdown")
    assert sheet.headers["x-content-type-options"] == "nosniff"
    assert 'attachment; filename="P0001-plan-v1.md"' == sheet.headers["content-disposition"]
    assert view["current"]["sha256"] in sheet.text and "DRAFT" not in sheet.text
    api.put(url, {"plan": {**PLAN, "seeds": 5}, "draft_seq": view["draft_seq"]})
    assert "DRAFT" not in api.get(f"{url}/export").text
    assert "DRAFT" in api.get(f"{url}/export?draft=true").text
    assert api.get(f"{url}/export?version=7").status_code == 404


def test_the_target_says_what_the_plan_must_provide(api: Any, ow: Any, ws_id: str, url: str) -> None:
    def target(ref: str) -> Any:
        config = {"venues": {"targets": [{"id": ref, "priority": "primary"}]}}
        assert api.patch(f"/api/workspaces/{ws_id}/config", config).status_code == 200
        return api.get(f"{url}?locale=en").json()["target"]

    strict = target("venue/iclr")
    assert strict["id"] == "venue/iclr" and strict["name"]
    assert (strict["E_min"], strict["min_seeds"], strict["ablation"]) == (4, 3, True)
    easier = target("tier/ccf-c-ai-ml-conf")  # names no number of seeds, but evidence above 2 needs three
    assert (easier["E_min"], easier["min_seeds"], easier["ablation"]) == (3, 3, False)
    assert target("tier/workshop-preprint") is None  # expects no experiment
    own = ow.points.add_user_point("Another idea", venue="A journal that Orange does not know").id
    assert api.get(f"/api/workspaces/{ws_id}/points/{own}/plan").json()["target"] is None


def test_an_import_says_how_far_the_plan_is(
    api: Any, ow: Any, clock: FrozenClock, tmp_path: Path, url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert bring(api, clock, tmp_path, url, "before", title="old")["plan"] is None
    clock.set(LOCK + 49 * HOUR)
    lock(api, url, plan=PLAN)
    out = bring(api, clock, tmp_path, url, "one", label="method", seed=2, metric="accuracy")
    plan = api.get(url).json()
    assert out["experiment"]["id"] == plan["current"]["experiment_id"] and not out["experiment_created"]
    assert out["plan"]["item"] == {"kind": "method", "name": "", "source": "label"}
    assert out["plan"]["datasets"] == ["CIFAR-100"] and out["plan"]["version"] == 1
    assert (out["plan"]["got"], out["plan"]["wanted"]) == (1, 6)
    assert [item["got"] for item in out["plan"]["to_run"]] == [1, 0] and out["plan"]["questions"] == []

    unsaid = bring(api, clock, tmp_path, url, "two", seed=3)
    assert unsaid["plan"]["item"]["kind"] is None
    assert unsaid["plan"]["questions"][0]["kind"] == "run_not_said"
    elsewhere = bring(api, clock, tmp_path, url, "three", label="method", seed=4, title="Another experiment")
    assert elsewhere["experiment_created"]
    short = bring(api, clock, tmp_path, url, "four", label="method", seed=5, point="P1")
    assert short["experiment"]["id"] == plan["current"]["experiment_id"]
    assert short["plan"]["not_counted"] is None

    failed = bring(api, clock, tmp_path, url, "five", label="method", seed=6, exit_code=1)
    assert failed["plan"]["not_counted"] == "not_succeeded" and failed["plan"]["got"] == short["plan"]["got"]
    monkeypatch.setattr(ow.plans, "view", lambda pid: {}["nothing"])
    broken = bring(api, clock, tmp_path, url, "six", label="method", seed=7)  # the run is imported all the same
    assert broken["plan"] is None and broken["run"]["id"] == "R0007"


def test_evidence_records_what_was_previewed(
    api: Any, clock: FrozenClock, tmp_path: Path, ws_id: str, url: str, pid: str, err: Any
) -> None:
    lock(api, url, plan=PLAN)
    arms: dict[str, list[str]] = {"method": [], "baseline": []}
    for seed in (1, 2, 3):
        for arm, label, value in (("method", "method", 0.93), ("baseline", "Dense transformer", 0.9)):
            out = bring(api, clock, tmp_path, url, f"{arm}{seed}", label=label, seed=seed, value=value + seed / 1000)
            arms[arm].append(out["run"]["id"])
    body = {"metric": "acc", "better": "higher", "rigor": YES, **arms}
    evidence = f"/api/workspaces/{ws_id}/points/{pid}/evidence"

    def preview() -> dict[str, Any]:
        response = api.post(evidence, {**body, "dry_run": True})
        assert response.status_code == 200, response.text
        return response.json()

    first = preview()
    answer = first["evidence"]["plan"]["answers"]["preregistered_metric"]
    assert answer["reason"] == "name_open" and answer["source"] == "user"
    values = {"accuracy": [{"name": "acc"}]}
    said = api.post(f"{url}/match", {"values": values, "plan_seq": first["plan_seq"]}).json()
    assert said["comparison"]["questions"] == [] and said["plan_seq"] > first["plan_seq"]
    stale = {**body, "revision": first["revision"], "plan_seq": first["plan_seq"]}
    err(api.post(evidence, stale), 409, "conflict")

    second = preview()
    assert second["evidence"]["plan"]["answers"]["preregistered_metric"]["reason"] == "planned_before_runs"
    pair = said["comparison"]["pairs"][0]
    asked = {k: pair[k] for k in ("metric", "split", "better", "method", "baseline", "ablation")}
    assert asked == {"split": None, "ablation": [], **{k: body[k] for k in ("metric", "better", "method", "baseline")}}

    lock(api, url, plan={**PLAN, "seeds": 5}, reason="more seeds")
    seen = {"revision": second["revision"], "plan_seq": second["plan_seq"]}
    err(api.post(evidence, {**body, **seen}), 409, "conflict")
    third = preview()
    assert [r["run"] for r in third["evidence"]["plan"]["left_out"]] == []
    # a run imported since the preview is no conflict: the evidence says that it was not used
    bring(api, clock, tmp_path, url, "late", label="method", seed=4, value=0.5)
    done = api.post(evidence, {**body, "revision": third["revision"], "plan_seq": third["plan_seq"]})
    assert done.status_code == 200, done.text
    recorded = api.get(f"/api/workspaces/{ws_id}/points/{pid}").json()["experiment_evidence"]
    assert recorded["plan"]["version"] == 2 and recorded["rigor"]["preregistered_metric"] is True

    view = api.get(url).json()
    assert view["evidence_since"] == []
    aside = {arms["method"][0]: {"kind": "none", "why": "wrong learning rate"}}
    after = api.post(f"{url}/match", {"runs": aside, "plan_seq": view["plan_seq"]}).json()
    (run,) = after["evidence_since"]
    assert (run["run"], run["why"], run["said"]) == (arms["method"][0], "set_aside", "wrong learning rate")
    assert api.get(f"/api/workspaces/{ws_id}/points/{pid}").json()["experiment_evidence"] == recorded
    assert [(r["run"], r["reason"]) for r in recorded["plan"]["left_out"]] == [("R0007", "not_selected")]
