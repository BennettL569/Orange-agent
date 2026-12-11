"""Run curves and the workspace ledger view over the REST API (read-only; no event, no file)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def _source(
    root: Path, metrics: list[dict[str, Any]] | None = None, run: dict[str, Any] | None = None
) -> Path:
    root.mkdir(parents=True)
    (root / "run.json").write_text(json.dumps(run or {"seed": 7, "exit_code": 0}), "utf-8")
    lines = metrics if metrics is not None else [{"step": 1, "acc": 0.5}, {"step": 2, "acc": 0.75}]
    (root / "metrics.jsonl").write_text("".join(json.dumps(x) + "\n" for x in lines), "utf-8")
    (root / "stdout.log").write_text("done\n", "utf-8")
    return root


def _import(api: Any, ws_id: str, src: Path, **fields: Any) -> dict[str, Any]:
    res = api.post(f"/api/workspaces/{ws_id}/runs:import", {"path": str(src), **fields})
    assert res.status_code == 201, res.text
    return res.json()


def test_curves_long_and_wide_and_filter(api: Any, ws_id: str, ow: Any, tmp_path: Path, err: Any) -> None:
    out = _import(
        api,
        ws_id,
        _source(
            tmp_path / "run",
            metrics=[
                {"name": "bleu", "value": 30.0, "split": "test", "step": 10},
                {"name": "bleu", "value": 31.5, "split": "test", "step": 20},
                {"step": 10, "loss": 1.2},
                "garbage",
            ],
        ),
        title="MT",
    )
    rid = out["run"]["id"]
    before = len(ow.workspace.events.read_all())
    curves = api.get(f"/api/workspaces/{ws_id}/runs/{rid}/curves").json()
    assert curves["run"] == rid
    assert curves["metrics"] == ["bleu", "loss"] and curves["lines"] == 4 and curves["skipped"] == 1
    assert not curves["truncated"]
    by = {(s["name"], s["split"], s["seed"]): s for s in curves["series"]}
    assert by[("bleu", "test", 7)]["points"] == [[10, 30.0], [20, 31.5]]
    assert by[("bleu", "test", 7)]["x"] == "step"
    assert by[("loss", None, 7)]["points"] == [[10, 1.2]]
    assert curves["source"]["file"] == f"{out['run']['dir']}/metrics.jsonl"
    assert len(curves["source"]["sha256"]) == 64
    # the metric filter (repeatable)
    only = api.get(f"/api/workspaces/{ws_id}/runs/{rid}/curves", params={"metric": ["loss"]}).json()
    assert only["metrics"] == ["loss"] and [s["name"] for s in only["series"]] == ["loss"]
    both = api.get(f"/api/workspaces/{ws_id}/runs/{rid}/curves", params={"metric": ["bleu", "loss"]}).json()
    assert both["metrics"] == ["bleu", "loss"]
    # a read-only view: no event was appended
    assert len(ow.workspace.events.read_all()) == before
    # bad ids and limits
    err(api.get(f"/api/workspaces/{ws_id}/runs/R0099/curves"), 404, "run.not_found")
    err(api.get(f"/api/workspaces/{ws_id}/runs/garbage/curves"), 404, "run.not_found")
    assert api.get(f"/api/workspaces/{ws_id}/runs/r1/curves").json()["run"] == rid  # normalised
    err(
        api.get(f"/api/workspaces/{ws_id}/runs/{rid}/curves", params={"metric": ["x" * 201]}),
        422,
        "validation_failed",
    )
    err(
        api.get(
            f"/api/workspaces/{ws_id}/runs/{rid}/curves", params={"metric": [f"m{i}" for i in range(51)]}
        ),
        422,
        "validation_failed",
    )


def test_curves_missing_or_linked_metrics_file(api: Any, ws_id: str, ow: Any, tmp_path: Path) -> None:
    # no metrics.jsonl at all (run.json + stdout.log only)
    src = tmp_path / "bare"
    src.mkdir()
    (src / "run.json").write_text('{"exit_code": 0}', "utf-8")
    (src / "stdout.log").write_text("done\n", "utf-8")
    out = _import(api, ws_id, src, title="Bare")
    curves = api.get(f"/api/workspaces/{ws_id}/runs/{out['run']['id']}/curves").json()
    assert curves["series"] == [] and curves["source"] is None and curves["metrics"] == []
    # a link planted after the import is never followed
    out2 = _import(api, ws_id, _source(tmp_path / "linked"), title="Linked")
    run_dir = Path(ow.workspace.root) / out2["run"]["dir"]
    outside = tmp_path / "outside.jsonl"
    outside.write_text('{"name": "secret", "value": 1.0}\n', "utf-8")
    (run_dir / "metrics.jsonl").unlink()
    os.symlink(outside, run_dir / "metrics.jsonl")
    curves = api.get(f"/api/workspaces/{ws_id}/runs/{out2['run']['id']}/curves").json()
    assert curves["series"] == [] and curves["source"] is None
    assert outside.read_text("utf-8") == '{"name": "secret", "value": 1.0}\n'


def test_curves_of_a_void_run_and_downsampling(api: Any, ws_id: str, tmp_path: Path) -> None:
    lines = [{"name": "loss", "value": 1.0 + (i % 7) / 100, "step": i} for i in range(3000)]
    lines[1500]["value"] = 99.0
    out = _import(api, ws_id, _source(tmp_path / "long", metrics=lines), title="Long", mark="for_paper")
    rid = out["run"]["id"]
    api.post(f"/api/workspaces/{ws_id}/runs/{rid}/mark", {"mark": "void", "reason": "bug"})
    curves = api.get(f"/api/workspaces/{ws_id}/runs/{rid}/curves").json()
    [series] = curves["series"]
    assert series["count"] == 3000 and series["downsampled"] and len(series["points"]) <= 2000
    assert 99.0 in [y for _x, y in series["points"]]


def _make(tmp_path: Path, name: str, metrics: list[dict[str, Any]]) -> Path:
    return _source(tmp_path / name, metrics=metrics)


def test_ledger_view(api: Any, ws_id: str, tmp_path: Path, err: Any) -> None:
    point = api.post(f"/api/workspaces/{ws_id}/points", {"idea": "Rank matters"}).json()["id"]
    a = _import(
        api,
        ws_id,
        _make(
            tmp_path, "a", [{"name": "acc", "value": 0.5, "split": "test"}, {"name": "loss", "value": 1.0}]
        ),
        title="A",
        point=point,
        mark="for_paper",
    )
    b = _import(api, ws_id, _make(tmp_path, "b", [{"name": "acc", "value": 0.9}]), title="B")
    rid_a, rid_b = a["run"]["id"], b["run"]["id"]
    url = f"/api/workspaces/{ws_id}/ledger"
    body = api.get(url).json()
    assert body["total"] == 3
    # oldest first (append order), each entry with its run's mark and citability
    assert [e["run_id"] for e in body["items"]] == [rid_a, rid_a, rid_b]
    assert [e["name"] for e in body["items"]] == ["acc", "loss", "acc"]
    assert all(e["citable"] and e["mark"] == "for_paper" for e in body["items"][:2])
    assert body["items"][2]["mark"] == "none" and body["items"][2]["citable"]
    assert body["items"][0]["experiment_id"] == a["run"]["experiment_id"]
    assert body["items"][0]["point_id"] == point
    # filters
    assert [e["name"] for e in api.get(url, params={"metric": "acc"}).json()["items"]] == ["acc", "acc"]
    assert api.get(url, params={"metric": "ac"}).json()["items"] == []  # exact match only
    assert api.get(url, params={"run": rid_b.lower()}).json()["total"] == 1
    assert api.get(url, params={"experiment": a["run"]["experiment_id"]}).json()["total"] == 2
    assert api.get(url, params={"point": point}).json()["total"] == 2
    # void runs: citable false, and the citable filter
    api.post(f"/api/workspaces/{ws_id}/runs/{rid_b}/mark", {"mark": "void", "reason": "bug"})
    body = api.get(url).json()
    assert body["items"][2]["citable"] is False and body["items"][2]["mark"] == "void"
    assert api.get(url, params={"citable": "true"}).json()["total"] == 2
    assert api.get(url, params={"citable": "false"}).json()["total"] == 1
    # mark filter (rid_a for_paper, rid_b void now)
    assert api.get(url, params={"mark": "for_paper"}).json()["total"] == 2
    assert api.get(url, params={"mark": "void"}).json()["total"] == 1
    assert api.get(url, params={"mark": "none"}).json()["total"] == 0
    err(api.get(url, params={"mark": "maybe"}), 422, "validation_failed")
    # pagination: total is the full count, items the page
    page = api.get(url, params={"limit": 2, "offset": 1}).json()
    assert page["total"] == 3 and [e["name"] for e in page["items"]] == ["loss", "acc"]
    assert api.get(url, params={"limit": 2, "offset": 5}).json()["items"] == []
    err(api.get(url, params={"limit": 0}), 422, "validation_failed")
    err(api.get(url, params={"limit": 2001}), 422, "validation_failed")
    err(api.get(url, params={"offset": -1}), 422, "validation_failed")
    # ids normalised and refused like list_runs
    err(api.get(url, params={"experiment": "garbage"}), 404, "experiment.not_found")
    err(api.get(url, params={"point": "garbage"}), 404, "experiment.point_not_found")
    err(api.get(url, params={"run": "garbage"}), 404, "run.not_found")
    assert api.get(url, params={"run": "R0099"}).json()["items"] == []
