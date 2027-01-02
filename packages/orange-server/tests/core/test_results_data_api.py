"""Datasets, figures / tables from the ledger and reproduction packages over the REST API."""

from __future__ import annotations

import json
import os
import zipfile
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest


def _run(api: Any, ws_id: str, tmp_path: Path, name: str, values: list[dict[str, Any]]) -> str:
    folder = tmp_path / "runs" / name
    folder.mkdir(parents=True)
    (folder / "run.json").write_text(json.dumps({"exit_code": 0, "seed": 1}), encoding="utf-8")
    (folder / "metrics.jsonl").write_text("".join(json.dumps(v) + "\n" for v in values), encoding="utf-8")
    res = api.post(f"/api/workspaces/{ws_id}/runs:import", {"path": str(folder), "title": "Sweep"})
    assert res.status_code == 201, res.text
    rid = res.json()["run"]["id"]
    assert api.post(f"/api/workspaces/{ws_id}/runs/{rid}/mark", {"mark": "for_paper"}).status_code == 200
    return rid


def test_datasets_round_trip(api: Any, err: Any, ws_id: str, tmp_path: Path) -> None:
    base = f"/api/workspaces/{ws_id}"
    src = tmp_path / "mnist"
    src.mkdir()
    (src / "train.csv").write_text("x\n1\n", encoding="utf-8")
    res = api.post(f"{base}/datasets:import", {"path": str(src), "name": "MNIST", "license": "CC-BY-SA-3.0"})
    assert res.status_code == 201, res.text
    ds = res.json()["dataset"]
    assert (
        ds["id"] == "D0001"
        and ds["path"] == "data/raw/mnist"
        and ds["status"] == "ok"
        and ds["license_known"]
    )
    listed = api.get(f"{base}/datasets").json()
    assert [d["id"] for d in listed["items"]] == ["D0001"]
    assert (
        listed["manifest"]["exists"] and not listed["manifest"]["stale"] and listed["runs_data_differs"] == []
    )
    assert api.get(f"{base}/datasets/D1").json()["name"] == "MNIST"
    patched = api.patch(f"{base}/datasets/D0001", {"revision": 0, "version": "1998"})
    assert patched.status_code == 200 and patched.json()["revision"] == 1
    err(api.patch(f"{base}/datasets/D0001", {"revision": 0, "version": "x"}), 409, "conflict")
    err(api.patch(f"{base}/datasets/D0001", {"colour": "red"}), 422, "validation_failed")
    err(api.post(f"{base}/datasets:import", {"path": "relative", "name": "x"}), 422, "data.path_invalid")
    err(
        api.post(f"{base}/datasets", {"path": "data/raw/mnist", "name": "again"}),
        409,
        "data.already_registered",
    )
    processed = tmp_path / "proj" / "data" / "processed" / "feat"
    processed.mkdir(parents=True)
    (processed / "f.csv").write_text("1\n", encoding="utf-8")
    reg = api.post(f"{base}/datasets", {"path": "data/processed/feat", "name": "Features"})
    assert reg.status_code == 201 and reg.json()["dataset"]["id"] == "D0002"
    (processed / "g.csv").write_text("2\n", encoding="utf-8")
    assert api.get(f"{base}/data/manifest").json()["stale"]
    rehashed = api.post(f"{base}/datasets/D0002/rehash").json()
    assert rehashed["changed"] and rehashed["dataset"]["files"] == 2
    assert not api.post(f"{base}/data/manifest").json()["stale"]
    assert api.delete(f"{base}/datasets/D0002").status_code == 204
    err(api.get(f"{base}/datasets/D0002"), 404, "data.not_found")


def test_reads_never_hash_and_the_check_route_does(api: Any, ow: Any, ws_id: str, tmp_path: Path) -> None:
    """After the hash cache is gone (a copied workspace), GET answers 'unchecked' without reading any
    file; POST …/data/manifest:check reads them and writes no manifest."""
    from orange_core.datasets.manifest import MANIFEST_NAME, data_root, hash_cache

    base = f"/api/workspaces/{ws_id}"
    src = tmp_path / "toy"
    src.mkdir()
    (src / "a.csv").write_text("x\n1\n", encoding="utf-8")
    (src / ".gitattributes").write_text("*.csv text\n", encoding="utf-8")
    res = api.post(f"{base}/datasets:import", {"path": str(src), "name": "Toy"})
    assert res.status_code == 201, res.text
    assert (
        res.json()["dataset"]["status"] == "ok" and "hidden_skipped:.gitattributes" in res.json()["warnings"]
    )
    paths = ow.workspace.paths
    manifest = data_root(paths) / MANIFEST_NAME
    written = manifest.read_bytes()
    hash_cache(paths).path.unlink()
    listed = api.get(f"{base}/datasets").json()
    assert [d["status"] for d in listed["items"]] == ["unchecked"]
    assert listed["manifest"]["unchecked"] == ["raw/toy/a.csv"] and not listed["manifest"]["stale"]
    assert api.get(f"{base}/datasets/D0001").json()["status"] == "unchecked"
    assert not hash_cache(paths).path.exists()  # the reads hashed nothing
    checked = api.post(f"{base}/data/manifest:check")
    assert checked.status_code == 200, checked.text
    body = checked.json()
    assert body["counts"]["unchecked"] == 0 and not body["stale"] and not body["written"]
    assert manifest.read_bytes() == written
    assert api.get(f"{base}/datasets/D0001").json()["status"] == "ok"


def test_import_too_large_is_413(
    api: Any, err: Any, ws_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orange_core.datasets import service as data_service

    original = data_service.DataImportLimits
    monkeypatch.setattr(data_service, "DataImportLimits", lambda: original(max_total_bytes=0))
    src = tmp_path / "big"
    src.mkdir()
    (src / "a.csv").write_text("1", encoding="utf-8")
    res = err(
        api.post(f"/api/workspaces/{ws_id}/datasets:import", {"path": str(src), "name": "x"}),
        413,
        "data.import_too_large",
    )
    assert res["details"]["what"] == "total"


def test_run_detail_has_the_data_manifest(api: Any, ws_id: str, tmp_path: Path) -> None:
    rid = _run(api, ws_id, tmp_path, "a", [{"name": "acc", "value": 0.8}])
    detail = api.get(f"/api/workspaces/{ws_id}/runs/{rid}").json()
    assert detail["data_manifest"] == {"recorded": None, "current": None, "status": "not_recorded"}


def test_charts_figures_and_preview(api: Any, err: Any, ws_id: str, tmp_path: Path) -> None:
    base = f"/api/workspaces/{ws_id}"
    a = _run(api, ws_id, tmp_path, "a", [{"name": "acc", "value": 0.8, "split": "val"},
                                         {"name": "acc", "value": 0.7, "split": "test"}])  # fmt: skip
    amb = err(
        api.post(f"{base}/charts", {"name": "acc", "metrics": ["acc"], "runs": [a]}),
        422,
        "results.ambiguous_values",
    )
    assert amb["details"]["splits"] == ["test", "val"]
    res = api.post(f"{base}/charts", {"name": "acc", "metrics": ["acc"], "runs": [a], "split": "test"})
    assert res.status_code == 201, res.text
    assert res.json()["status"] == "ok" and res.json()["preview"]
    err(api.post(f"{base}/charts", {"name": "acc", "metrics": ["acc"], "runs": [a], "split": "test"}), 409,
        "results.figure_exists")  # fmt: skip
    err(api.post(f"{base}/charts", {"name": "x", "metrics": ["acc"], "colour": 1}), 422, "validation_failed")
    figures = api.get(f"{base}/figures").json()["items"]
    assert [f["name"] for f in figures] == ["acc.pdf"]
    detail = api.get(f"{base}/figures/acc.pdf").json()
    assert detail["chart"]["metrics"] == ["acc"] and detail["chart_data"]["format"] == "orange-chart"
    # the same chart for a column of a two-column paper
    redrawn = api.post(f"{base}/figures/acc.pdf/redraw", {"width_mm": 88})
    assert redrawn.status_code == 200 and redrawn.json()["chart"] == detail["chart"] | {"width_mm": 88}
    assert redrawn.json()["provenance"]["ledger_entries"] == detail["provenance"]["ledger_entries"]
    assert api.post(f"{base}/figures/acc.pdf/redraw", {}).json()["chart"]["width_mm"] == 88
    err(api.post(f"{base}/figures/acc.pdf/redraw", {"width_mm": 20}), 422, "results.invalid")
    err(api.post(f"{base}/figures/acc.pdf/redraw", {"runs": []}), 422, "validation_failed")
    err(api.post(f"{base}/figures/none.pdf/redraw", {}), 404, "results.figure_not_found")
    wide = {"name": "wide", "metrics": ["acc"], "split": "test", "width_mm": 201}
    refused = err(api.post(f"{base}/charts", wide), 422, "results.invalid")
    assert refused["details"] == {"field": "width_mm", "reason": "width"}
    preview = api.get(f"{base}/figures/acc.pdf/preview")
    assert preview.status_code == 200 and preview.headers["content-type"].startswith("image/svg+xml")
    assert preview.headers["x-content-type-options"] == "nosniff"
    assert "sandbox" in preview.headers["content-security-policy"]
    assert preview.headers["cache-control"] == "no-store"
    folder = tmp_path / "proj" / "results" / "figures"
    (folder / "hand.pdf").write_bytes(b"%PDF-1.4 hand")
    err(api.get(f"{base}/figures/hand.pdf/preview"), 404, "results.no_preview")
    err(api.post(f"{base}/figures/hand.pdf/redraw", {"width_mm": 88}), 409, "results.chart_not_redrawn")
    err(api.get(f"{base}/figures/.hidden.png/preview"), 422, "results.invalid")
    os.symlink(tmp_path / "proj" / "orange.toml", folder / "link.png")
    err(api.get(f"{base}/figures/link.png/preview"), 422, "results.invalid")
    reg = api.post(f"{base}/figures/hand.pdf/provenance", {"generator": "author", "note": "drawn by hand"})
    assert reg.status_code == 200 and reg.json()["status"] == "ok"
    err(api.post(f"{base}/figures/acc.pdf/provenance", {"generator": "author"}), 409, "results.figure_exists")


def test_tables(api: Any, err: Any, ws_id: str, tmp_path: Path) -> None:
    base = f"/api/workspaces/{ws_id}"
    a = _run(api, ws_id, tmp_path, "a", [{"name": "acc", "value": 0.8}])
    res = api.post(f"{base}/tables", {"name": "main", "metrics": ["acc"], "runs": [a]})
    assert res.status_code == 201, res.text
    assert api.get(f"{base}/tables").json()["items"][0]["name"] == "main"
    detail = api.get(f"{base}/tables/main").json()
    assert f"\\ov{{{a}.acc.s1}}" in detail["tex"]
    err(api.get(f"{base}/tables/none"), 404, "results.table_not_found")


def test_repro_export_and_download(api: Any, err: Any, ws_id: str, tmp_path: Path) -> None:
    base = f"/api/workspaces/{ws_id}"
    a = _run(api, ws_id, tmp_path, "a", [{"name": "acc", "value": 0.8}])
    res = api.post(f"{base}/repro", {"runs": [a]})
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["zip"] and body["in_workspace"] and body["manifest"]["runs"] == [a]
    assert body["relative_path"].startswith("results/repro/repro-")
    download = api.get(body["download"])
    assert download.status_code == 200 and download.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(BytesIO(download.content)) as zf:
        assert any(n.endswith("/CHECKSUMS.sha256") for n in zf.namelist())
    err(api.get(f"{base}/repro/other.zip"), 404, "repro.not_found")
    err(api.post(f"{base}/repro", {"runs": []}), 422, "repro.nothing_to_export")
    err(api.post(f"{base}/repro", {"runs": [a], "out": "relative/x"}), 422, "repro.destination_invalid")
