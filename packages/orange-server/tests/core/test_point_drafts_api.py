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


def test_upload_pdfs_one_by_one_then_add_the_point(api: Any, ws_id: str) -> None:
    """A browser uploads each PDF in its own request (``POST …/points:pdf``) and adds the point with
    ``stored`` references: no request carries more than one PDF."""
    first, second = build_pdf([["First paper"]]), build_pdf([["Second paper"]])
    up1 = api.post(f"/api/workspaces/{ws_id}/points:pdf", {"name": "first.pdf", "content_base64": _b64(first)})
    assert up1.status_code == 201, up1.text
    ref1 = up1.json()
    assert ref1["name"] == "first.pdf" and ref1["size"] == len(first)
    assert ref1["path"].startswith("references/pdf/") and ref1["path"].endswith("-first.pdf")
    root = _root(api, ws_id)
    assert (root / ref1["path"]).read_bytes() == first
    again = api.post(f"/api/workspaces/{ws_id}/points:pdf", {"name": "first.pdf", "content_base64": _b64(first)})
    assert again.json() == ref1  # the same file is stored once
    ref2 = api.post(
        f"/api/workspaces/{ws_id}/points:pdf", {"name": "second.pdf", "content_base64": _b64(second)}
    ).json()
    created = api.post(
        f"/api/workspaces/{ws_id}/points",
        {
            "idea": "Sparse attention for protein folding",
            "pdfs": [
                {"name": "first.pdf", "stored": {"path": ref1["path"], "sha256": ref1["sha256"]}},
                {"stored": {"path": ref2["path"], "sha256": ref2["sha256"]}},
            ],
            "draft": True,
        },
    )
    assert created.status_code == 201, created.text
    pdfs = created.json()["user_inputs"]["pdfs"]
    assert pdfs == [ref1, ref2]  # without a name the stored file's own name is shown (no hash prefix)


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ({"name": "a.pdf", "content_base64": _b64(b"plain text")}, "not_pdf"),
        ({"name": "a.pdf", "content_base64": "%%%not base64"}, "invalid_base64"),
        ({"name": "a.pdf", "content_base64": ""}, "empty"),
    ],
)
def test_pdf_uploads_are_refused(api: Any, ws_id: str, err: Any, body: dict[str, Any], reason: str) -> None:
    response = api.post(f"/api/workspaces/{ws_id}/points:pdf", body)
    assert err(response, 422, "points.pdf_rejected")["details"]["reason"] == reason
    assert "plain text" not in response.text


def test_stored_pdfs_must_be_this_workspaces_unchanged_uploads(
    api: Any, ws_id: str, err: Any, tmp_path: Path
) -> None:
    pdf = build_pdf([["A paper"]])
    ref = api.post(f"/api/workspaces/{ws_id}/points:pdf", {"name": "a.pdf", "content_base64": _b64(pdf)}).json()
    root = _root(api, ws_id)
    other = root / "notes.pdf"
    other.write_bytes(pdf)
    digest = ref["sha256"]
    wrong = [
        {"path": ref["path"], "sha256": "0" * 64},  # not the stored content
        {"path": "notes.pdf", "sha256": digest},  # not under references/pdf/
        {"path": "references/pdf/../../notes.pdf", "sha256": digest},
        {"path": str(other), "sha256": digest},  # absolute
        {"path": "references/pdf/missing.pdf", "sha256": digest},
    ]
    for stored in wrong:
        response = api.post(f"/api/workspaces/{ws_id}/points", {"idea": "x", "pdfs": [{"stored": stored}]})
        assert err(response, 422, "points.pdf_rejected")["details"]["reason"] == "not_a_file", stored
    both = {"name": "a.pdf", "content_base64": _b64(pdf), "stored": {"path": ref["path"], "sha256": digest}}
    response = api.post(f"/api/workspaces/{ws_id}/points", {"idea": "x", "pdfs": [both]})
    assert err(response, 422, "points.pdf_rejected")["details"]["reason"] == "empty"
    (root / ref["path"]).write_bytes(pdf + b"%changed")
    stored = {"path": ref["path"], "sha256": digest}
    response = api.post(f"/api/workspaces/{ws_id}/points", {"idea": "x", "pdfs": [{"stored": stored}]})
    assert err(response, 422, "points.pdf_rejected")["details"]["reason"] == "not_a_file"
    assert api.get(f"/api/workspaces/{ws_id}/points").json()["items"] == []


def test_one_pdf_upload_fits_under_the_request_size_cap() -> None:
    """The browser sends every PDF in its own request: one of the largest allowed fits in a body."""
    from orange_core.explore.references import MAX_UPLOAD_PDF_BYTES
    from orange_server.app import MAX_BODY_BYTES
    from orange_server.routes.points import MAX_PDF_BASE64_CHARS

    base64_chars = -(-MAX_UPLOAD_PDF_BYTES // 3) * 4
    assert base64_chars * 77 // 76 <= MAX_PDF_BASE64_CHARS  # with MIME line breaks
    assert MAX_PDF_BASE64_CHARS + 4096 < MAX_BODY_BYTES  # plus the JSON around it


def test_the_web_validation_patch_is_accepted(api: Any, manual: str, err: Any) -> None:
    """The web's Edit card sends the whole validation plan with every text field a string (the SDK reads
    an empty field as ``null``, which the core model refuses)."""
    point = api.post(f"/api/workspaces/{manual}/points", {"idea": "Voting for QA", "draft": True}).json()
    assert point["validation"]["upgrade_experiment"] == ""
    url = f"/api/workspaces/{manual}/points/{point['id']}"
    sent = {
        "kind": point["validation"]["kind"],
        "mve_plan": "Run five seeds",
        "success_threshold": "",
        "kill_criteria": "No gain on two seeds",
        "upgrade_experiment": "",
    }
    with_null = {**sent, "upgrade_experiment": None}
    refused = err(
        api.patch(url, {"revision": point["revision"], "patch": {"validation": with_null}}), 422, "validation_failed"
    )
    assert refused["details"]["errors"][0]["loc"] == "validation.upgrade_experiment"
    edited = api.patch(url, {"revision": point["revision"], "patch": {"validation": sent}})
    assert edited.status_code == 200, edited.text
    assert edited.json()["validation"]["kill_criteria"] == "No gain on two seeds"
    resources = {"datasets": ["CASP15"], "compute": "1 GPU-hour", "est_cost_cny": None}
    edited = api.patch(url, {"revision": edited.json()["revision"], "patch": {"resources": resources}})
    assert edited.status_code == 200, edited.text
