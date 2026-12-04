"""Adding points as card drafts (plan §5.2.1): PDFs, venue validation, confirmation. (The jobs and
imports: tests/jobs/test_point_drafts_jobs.py.)"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any

import pytest
from orange_core.kb.testing import build_pdf


@pytest.fixture
def manual(api: Any, ws_id: str) -> str:
    response = api.patch(f"/api/workspaces/{ws_id}/config", {"points": {"verify_mode": "manual"}})
    assert response.status_code == 200, response.text
    return ws_id


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _root(api: Any, ws: str) -> Path:
    return Path(api.get(f"/api/workspaces/{ws}").json()["path"])


def test_add_a_draft_with_pdfs_and_a_venue(api: Any, ws_id: str, tmp_path: Path) -> None:
    pdf = build_pdf([["Attention Is All You Need", "arXiv:1706.03762"]])
    local = tmp_path / "local paper.pdf"
    local.write_bytes(build_pdf([["Another paper"]]))
    created = api.post(
        f"/api/workspaces/{ws_id}/points",
        {
            "idea": "Sparse attention for protein folding",
            "datasets": ["CASP15", "CASP15", "PDB"],
            "papers": ["arXiv:1706.03762", "A paper title"],
            "pdfs": [{"name": "attention.pdf", "content_base64": _b64(pdf)}, {"path": str(local)}],
            "venue": "tier/ccf-a-ai-ml-conf",
            "draft": True,
        },
    )
    assert created.status_code == 201, created.text
    point = created.json()
    assert point["status"] == "draft"  # not queued although verify_mode is "auto"
    assert point["draft_job"] is None  # no job host in these tests: the point simply stays a draft
    assert point["draft"] == {"job_id": None, "completed": False, "error": None}
    inputs = point["user_inputs"]
    assert inputs["venue"] == "tier/ccf-a-ai-ml-conf" and inputs["datasets"] == ["CASP15", "PDB"]
    assert [p["name"] for p in inputs["pdfs"]] == ["attention.pdf", "local paper.pdf"]
    root = _root(api, ws_id)
    for stored in inputs["pdfs"]:
        assert stored["path"].startswith("references/pdf/") and (root / stored["path"]).is_file()
    assert (root / inputs["pdfs"][0]["path"]).read_bytes() == pdf


@pytest.mark.parametrize(
    ("pdfs", "reason"),
    [
        ([{"name": "a.pdf", "content_base64": _b64(b"plain text")}], "not_pdf"),
        ([{"name": "a.pdf", "content_base64": "%%%not base64"}], "invalid_base64"),
        ([{"path": "/nonexistent/paper.pdf"}], "not_a_file"),
        ([{"name": "a.pdf", "content_base64": _b64(build_pdf([["x"]]))}] * 6, "too_many"),
        ([{"name": "a.pdf"}], "empty"),
    ],
)
def test_pdfs_are_refused(api: Any, ws_id: str, err: Any, pdfs: list[dict[str, Any]], reason: str) -> None:
    response = api.post(f"/api/workspaces/{ws_id}/points", {"idea": "x", "pdfs": pdfs, "draft": True})
    body = err(response, 422, "points.pdf_rejected")
    assert body["details"]["reason"] == reason
    assert "plain text" not in response.text  # file content is never echoed
    assert api.get(f"/api/workspaces/{ws_id}/points").json()["items"] == []


def test_unknown_venue_is_refused(api: Any, ws_id: str, err: Any) -> None:
    err(api.post(f"/api/workspaces/{ws_id}/points", {"idea": "x", "venue": "nowhere"}), 422, "venues.not_found")


def test_confirm_a_draft(api: Any, manual: str, err: Any) -> None:
    point = api.post(f"/api/workspaces/{manual}/points", {"idea": "Voting for QA", "draft": True}).json()
    url = f"/api/workspaces/{manual}/points/{point['id']}"
    refused = err(api.post(f"{url}/verify", {}), 409, "point.invalid_transition")
    assert refused["details"]["reason"] == "not_confirmed"
    err(api.post(f"{url}/confirm", {"revision": point["revision"] + 5}), 409, "conflict")
    err(api.post(f"{url}/confirm", {"patch": {"status": "verified"}}), 422, "point.field_not_editable")
    confirmed = api.post(
        f"{url}/confirm", {"revision": point["revision"], "patch": {"hypothesis": "Voting helps by 2 points."}}
    )
    assert confirmed.status_code == 200, confirmed.text
    data = confirmed.json()
    assert data["status"] == "unverified" and data["hypothesis"] == "Voting helps by 2 points."
    err(api.post(f"{url}/confirm", {}), 409, "point.invalid_transition")


def test_confirm_in_auto_mode_queues(api: Any, ws_id: str) -> None:
    point = api.post(f"/api/workspaces/{ws_id}/points", {"idea": "Voting for QA", "draft": True}).json()
    confirmed = api.post(f"/api/workspaces/{ws_id}/points/{point['id']}/confirm")
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["status"] == "queued"
