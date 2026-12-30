"""The one-way Word export REST routes."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest
from orange_core.papers.errors import PandocNotFound, WordRunning
from orange_core.papers.word import PandocInfo, WordResult


def create(api: Any, ws_id: str) -> dict[str, Any]:
    response = api.post(f"/api/workspaces/{ws_id}/papers", {"title": "Word paper", "authors": [{"name": "Ada Lovelace"}]})
    assert response.status_code == 201, response.text
    return response.json()


def fake_pipeline(monkeypatch: pytest.MonkeyPatch) -> None:
    import orange_core.papers.service as service_mod

    monkeypatch.setattr(service_mod, "find_pandoc", lambda: PandocInfo("/fake/pandoc", (3, 9), "3.9", True))

    def run(prepared, **kwargs):
        data = b"word-file-bytes"
        result = WordResult(
            ok=True,
            stage="done",
            paper=prepared.paper_id,
            file=f"{prepared.rel_dir}/export/{prepared.paper_id}.docx",
            sha256=hashlib.sha256(data).hexdigest(),
            bytes=len(data),
            pandoc_version="3.9",
            csl=kwargs["csl"].id,
            reference_doc="custom" if kwargs.get("reference_doc") is not None else "default",
            sources_sha256=prepared.sources_sha256,
            equations=1,
            figures=2,
            tables=3,
        )
        return result, data

    monkeypatch.setattr(service_mod, "run_word_export", run)


def test_word_routes_result_report_and_download(api: Any, ws_id: str, ow: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_pipeline(monkeypatch)
    paper = create(api, ws_id)
    response = api.post(f"/api/workspaces/{ws_id}/papers/W0001/word", {"timeout_s": 60})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["ok"] is True
    assert (result["figures"], result["tables"], result["equations"]) == (2, 3, 1)
    report = api.get(f"/api/workspaces/{ws_id}/papers/W0001/word")
    assert report.status_code == 200
    assert report.json()["sha256"] == result["sha256"]
    download = api.get(f"/api/workspaces/{ws_id}/papers/W0001/word/file")
    assert download.status_code == 200
    assert download.content == b"word-file-bytes"
    assert download.headers["content-type"].startswith("application/vnd.openxmlformats-officedocument.wordprocessingml.document")
    assert download.headers["content-disposition"] == 'attachment; filename="W0001.docx"'
    assert download.headers["x-content-type-options"] == "nosniff"
    path = Path(ow.workspace.root) / paper["dir"] / "export" / "W0001.docx"
    path.write_bytes(b"changed")
    assert api.get(f"/api/workspaces/{ws_id}/papers/W0001/word/file").status_code == 404


def test_word_gate_failure_is_a_result_and_missing_report_is_404(api: Any, ws_id: str, ow: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    import orange_core.papers.service as service_mod

    monkeypatch.setattr(service_mod, "find_pandoc", lambda: PandocInfo("/fake/pandoc", (3, 9), "3.9", True))
    paper = create(api, ws_id)
    assert api.get(f"/api/workspaces/{ws_id}/papers/W0001/word").status_code == 404
    (Path(ow.workspace.root) / paper["dir"] / "sections" / "introduction.tex").write_text("\\input{/etc/passwd}\n")
    response = api.post(f"/api/workspaces/{ws_id}/papers/W0001/word", {})
    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert response.json()["stage"] == "sanitize"
    assert response.json()["errors"][0]["code"] == "unsafe_path"
    assert not (Path(ow.workspace.root) / paper["dir"] / "export" / "W0001.docx").exists()
    assert api.post(f"/api/workspaces/{ws_id}/papers/W0001/word", {"timeout_s": 5}).status_code == 422


def test_word_option_and_pandoc_errors(api: Any, err: Any, ws_id: str, monkeypatch: pytest.MonkeyPatch) -> None:
    import orange_core.papers.service as service_mod

    monkeypatch.setattr(service_mod, "find_pandoc", lambda: PandocInfo("/fake/pandoc", (3, 9), "3.9", True))
    create(api, ws_id)
    bad = err(api.post(f"/api/workspaces/{ws_id}/papers/W0001/word", {"csl": "relative.csl"}), 422, "papers.word_option_invalid")
    assert bad["details"] == {"field": "csl", "reason": "not_absolute"}

    def missing():
        raise PandocNotFound("missing", details={"reason": "missing", "version": "", "minimum": "3.1"})

    monkeypatch.setattr(service_mod, "find_pandoc", missing)
    response = err(api.post(f"/api/workspaces/{ws_id}/papers/W0001/word", {}), 424, "papers.pandoc_not_found")
    assert response["details"]["reason"] == "missing"


def test_parallel_word_export_is_409(api: Any, err: Any, ws_id: str, ow: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    import orange_core.papers.service as service_mod

    monkeypatch.setattr(service_mod, "find_pandoc", lambda: PandocInfo("/fake/pandoc", (3, 9), "3.9", True))
    create(api, ws_id)
    lock = ow.papers._lock("W0001", timeout=0, purpose="word")
    lock.acquire()
    try:
        with pytest.raises(WordRunning):
            ow.papers.export_word("W0001")
        response = err(api.post(f"/api/workspaces/{ws_id}/papers/W0001/word", {}), 409, "papers.word_running")
        assert response["details"]["paper"] == "W0001"
    finally:
        lock.release()
