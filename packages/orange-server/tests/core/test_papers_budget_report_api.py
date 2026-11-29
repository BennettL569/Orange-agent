"""Writing package export and the cost baseline report over the REST API."""

from __future__ import annotations

import io
import json
import shutil
import zipfile
from pathlib import Path
from typing import Any

from orange_core.budget.events import ChargeData, LiteratureUseData
from orange_core.points.states import Action, PointStatus
from orange_core.shared_types import EvidenceType


def _verified_point(ow: Any) -> str:
    p = ow.points.create_candidate(
        title="Graph transfer for molecules",
        problem="Few labels.",
        hypothesis="Citation-graph pretraining transfers.",
        method="GIN",
        validation={"kind": "reasoning", "upgrade_experiment": "3 seeds on QM9"},
    )
    ow.points.transition(p.id, Action.ENQUEUE)
    ow.points.transition(p.id, Action.START_VERIFY)
    ow.points.finish_verification(p.id, PointStatus.VERIFIED, evidence_type=EvidenceType.REASONING)
    return p.id


def test_pack_default_destination_and_download(api: Any, err: Any, ws_id: str, ow: Any) -> None:
    pid = _verified_point(ow)
    other = ow.points.add_user_point("Unverified idea").id
    res = api.post(f"/api/workspaces/{ws_id}/papers:pack", {"points": [pid, other.lower()]})
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["in_workspace"] and not body["zip"] and body["relative_path"].startswith("papers/packs/writing-pack-")
    path = Path(body["path"])
    assert (path / "manifest.json").is_file() and (path / f"points/{pid}/card.md").is_file()
    manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest == body["manifest"]
    assert [p["id"] for p in manifest["points"]] == [pid, other]
    assert {"code": "point_not_verified", "point_id": other, "detail": "queued"} in body["warnings"]
    assert "download" not in body

    zipped = api.post(f"/api/workspaces/{ws_id}/papers:pack", {"points": [pid], "zip": True}).json()
    assert zipped["zip"] and zipped["download"] == f"/api/workspaces/{ws_id}/papers/packs/{zipped['name']}"
    got = api.get(zipped["download"])
    assert got.status_code == 200 and got.headers["content-type"] == "application/zip"
    assert zipped["name"] in got.headers["content-disposition"]
    names = zipfile.ZipFile(io.BytesIO(got.content)).namelist()
    assert f"{zipped['name'][:-4]}/manifest.json" in names
    err(api.get(f"/api/workspaces/{ws_id}/papers/packs/writing-pack-nope.zip"), 404, "papers.pack_not_found")
    traversal = api.get(f"/api/workspaces/{ws_id}/papers/packs/..%2F..%2Forange.toml")
    assert traversal.status_code == 404 and traversal.json()["error"]["code"] in ("not_found", "papers.pack_not_found")
    err(api.get(f"/api/workspaces/{ws_id}/papers/packs/{body['name']}"), 404, "papers.pack_not_found")  # a folder


def test_pack_errors(api: Any, err: Any, ws_id: str, ow: Any, tmp_path: Path) -> None:
    pid = _verified_point(ow)
    url = f"/api/workspaces/{ws_id}/papers:pack"
    err(api.post(url, {"points": [pid, "P0042"]}), 404, "point.not_found")
    err(api.post(url, {"points": []}), 422, "validation_failed")
    err(api.post(url, {"points": [pid], "venue": "tier/nope"}), 404, "venues.not_found")
    bad = err(api.post(url, {"points": [pid], "out": "relative/x"}), 422, "papers.destination_invalid")
    assert bad["details"]["reason"] == "not_absolute"
    internal = str(ow.workspace.paths.dot_orange)
    assert err(api.post(url, {"points": [pid], "out": internal}), 422, "papers.destination_invalid")["details"][
        "reason"
    ] == "internal"
    out = tmp_path / "my-pack.zip"
    ok = api.post(url, {"points": [pid], "out": str(out), "zip": True})
    assert ok.status_code == 201 and Path(ok.json()["path"]) == out.resolve() and not ok.json()["in_workspace"]
    assert "download" not in ok.json() and zipfile.is_zipfile(out)
    err(api.post(url, {"points": [pid], "out": str(out), "zip": True}), 409, "papers.destination_exists")
    # an existing folder receives the package inside it
    inside = api.post(url, {"points": [pid], "out": str(tmp_path)}).json()
    assert Path(inside["path"]).parent == tmp_path.resolve()
    # mutations need the client header (CSRF control)
    plain = api.client.post(url, json={"points": [pid]}, headers=api.headers)
    assert plain.status_code == 403


def test_pack_into_a_linked_papers_folder(api: Any, ws_id: str, ow: Any, tmp_path: Path) -> None:
    """``papers/`` linked to a folder elsewhere (another disk): the package is written through the
    link and the response carries the workspace path, not a 500."""
    pid = _verified_point(ow)
    papers = ow.workspace.paths.papers
    elsewhere = tmp_path / "other-disk" / "papers"
    elsewhere.parent.mkdir(parents=True)
    if papers.exists():
        shutil.move(str(papers), elsewhere)
    else:
        elsewhere.mkdir()
    papers.symlink_to(elsewhere, target_is_directory=True)
    url = f"/api/workspaces/{ws_id}/papers:pack"
    res = api.post(url, {"points": [pid], "zip": True})
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["in_workspace"] and body["relative_path"] == f"papers/packs/{body['name']}"
    assert Path(body["path"]).parent == (elsewhere / "packs").resolve() and Path(body["path"]).is_file()
    got = api.get(body["download"])
    assert got.status_code == 200 and zipfile.is_zipfile(io.BytesIO(got.content))
    folder = api.post(url, {"points": [pid]}).json()
    assert folder["relative_path"] == f"papers/packs/{folder['name']}" and "download" not in folder


def test_budget_report(api: Any, err: Any, ws_id: str, ow: Any) -> None:
    empty = api.get(f"/api/workspaces/{ws_id}/budget/report").json()
    assert empty["target"] == {"target": 5.0, "currency": "CNY", "p50": None, "verifications": 0, "status": "no_data"}
    assert empty["notes"] == ["no_data"]
    pid = ow.points.add_user_point("Idea").id
    ow.budget.record_charge(
        ChargeData(cost_usd=0.5, role="judge", model="openai:gpt-5", job_id="J0001", point_id=pid, stage="verify")
    )
    ow.budget.record_literature_use(
        LiteratureUseData(job_id="J0001", point_id=pid, stage="verify", requests={"openalex": 2, "crossref": 1})
    )
    report = api.get(f"/api/workspaces/{ws_id}/budget/report").json()
    assert report["version"] == 1 and report["sources"] == ["crossref", "openalex"]
    assert report["per_verification"]["units"] == 1
    assert report["per_verification"]["cost"]["p50"] == round(0.5 * ow.budget.usd_to_cny, 6)
    assert report["per_point"]["literature_by_source"]["openalex"]["p50"] == 2
    assert report["target"]["status"] == "pass"
    assert api.get(f"/api/workspaces/{ws_id}/budget/report", params={"job": "J0002"}).json()["totals"]["calls"] == 0
    assert api.get(f"/api/workspaces/{ws_id}/budget/report", params={"since": "2999-01-01"}).json()["notes"] == [
        "no_data"
    ]
    err(api.get(f"/api/workspaces/{ws_id}/budget/report", params={"since": "yesterday"}), 422, "validation_failed")
    patched = api.patch(f"/api/workspaces/{ws_id}/config", {"budget": {"verify_cost_target": 1}})
    assert patched.status_code == 200, patched.text
    assert api.get(f"/api/workspaces/{ws_id}/budget/report").json()["target"]["status"] == "fail"
