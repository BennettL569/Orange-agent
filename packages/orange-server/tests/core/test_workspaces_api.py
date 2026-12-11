"""Version, workspaces (list / open / init / summary) and the error envelope."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from orange_core.jobs import JobState
from orange_core.questions import QuestionService


def test_version(client: TestClient) -> None:
    body = client.get("/api/version").json()
    assert body["name"] == "orange"
    assert body["api_version"] == 1
    assert body["version"] and body["min_client_version"]


def test_init_list_open_and_summary(api: Any, tmp_path: Path, err: Any) -> None:
    assert api.get("/api/workspaces").json() == {"items": []}
    created = api.post(
        "/api/workspaces", {"path": str(tmp_path / "a"), "init": True, "name": "Alpha", "locale": "zh-CN"}
    )
    assert created.status_code == 201, created.text
    ref = created.json()
    assert ref["name"] == "Alpha"
    assert ref["ui_locale"] == "zh-CN"
    assert ref["read_only"] is False
    assert ref["read_only_reason"] is None
    assert ref["storage_warnings"] == []
    assert Path(ref["path"]) == (tmp_path / "a").resolve()

    listed = api.get("/api/workspaces").json()["items"]
    assert [w["id"] for w in listed] == [ref["id"]]
    assert listed[0]["open"] is True and listed[0]["missing"] is False

    # open again (no init) returns the same workspace
    reopened = api.post("/api/workspaces", {"path": str(tmp_path / "a"), "init": False})
    assert reopened.status_code == 200
    assert reopened.json()["id"] == ref["id"]

    # init twice → 409; opening a plain folder → 404
    err(
        api.post("/api/workspaces", {"path": str(tmp_path / "a"), "init": True}),
        409,
        "workspace.already_exists",
    )
    (tmp_path / "plain").mkdir()
    err(
        api.post("/api/workspaces", {"path": str(tmp_path / "plain"), "init": False}),
        404,
        "workspace.not_found",
    )

    summary = api.get(f"/api/workspaces/{ref['id']}").json()
    assert summary["id"] == ref["id"]
    assert summary["read_only_reason"] is None
    assert summary["last_seq"] >= 1
    assert summary["counts_by_status"] == {}
    assert summary["open_questions"] == 0 and summary["blocking_questions"] == 0
    assert summary["running_jobs"] == []
    assert summary["budget"]["currency"] == "CNY"
    assert summary["budget"]["limit"] is None


def test_summary_counts_questions_jobs(api: Any, ws_id: str, ow: Any) -> None:
    api.patch(f"/api/workspaces/{ws_id}/config", {"points": {"verify_mode": "manual"}})
    api.post(f"/api/workspaces/{ws_id}/points", {"idea": "Use graph networks for crack paths"})
    api.post(f"/api/workspaces/{ws_id}/points", {"idea": "Second idea"})
    QuestionService(ow.workspace).ask(
        "Which dataset?", "It decides the test.", category="dataset", asked_by="verifier"
    )
    QuestionService(ow.workspace).ask("Wording?", "Style.", category="wording", asked_by="writer")
    ow.jobs.add(JobState.RUNNING)
    ow.jobs.add(JobState.COMPLETED)
    summary = api.get(f"/api/workspaces/{ws_id}").json()
    assert summary["counts_by_status"] == {"unverified": 2}
    assert summary["open_questions"] == 2
    assert summary["blocking_questions"] == 1
    assert [j["id"] for j in summary["running_jobs"]] == ["J0001"]
    assert summary["running_jobs"][0]["progress"] is None
    assert summary["last_seq"] == ow.workspace.state.last_seq


def test_registered_workspace_is_opened_lazily(api: Any, tmp_path: Path, state: Any) -> None:
    from orange_core.workspace import init_workspace

    ws = init_workspace(tmp_path / "lazy", name="Lazy", git=False)
    ws.close()
    assert ws.id not in {w.id for w in state.workspaces.opened()}
    listed = {w["id"]: w for w in api.get("/api/workspaces").json()["items"]}
    assert listed[ws.id]["open"] is False
    summary = api.get(f"/api/workspaces/{ws.id}")
    assert summary.status_code == 200
    assert summary.json()["name"] == "Lazy"


def test_missing_workspace_folder(api: Any, tmp_path: Path, err: Any) -> None:
    import shutil

    from orange_core.workspace import init_workspace

    ws = init_workspace(tmp_path / "gone", name="Gone", git=False)
    ws.close()
    shutil.rmtree(tmp_path / "gone")
    listed = {w["id"]: w for w in api.get("/api/workspaces").json()["items"]}
    assert listed[ws.id]["missing"] is True
    e = err(api.get(f"/api/workspaces/{ws.id}"), 404, "workspace.not_found")
    assert e["details"]["missing"] is True


def test_unknown_workspace_is_404(api: Any, err: Any) -> None:
    err(api.get("/api/workspaces/00000000-0000-4000-8000-000000000000"), 404, "workspace.not_found")
    err(api.get("/api/workspaces/nope/points"), 404, "workspace.not_found")


def test_validation_error_envelope_does_not_echo_input(api: Any, err: Any) -> None:
    e = err(
        api.post("/api/workspaces", {"init": True, "name": "sk-secret-value-123456"}),
        422,
        "validation_failed",
    )
    assert any(item["loc"][-1] == "path" for item in e["details"]["errors"])
    assert "sk-secret-value-123456" not in str(e)
    e = err(api.post("/api/workspaces", {"path": "/x", "locale": "fr"}), 422, "validation_failed")


def test_unknown_routes_use_the_envelope(api: Any, err: Any) -> None:
    err(api.get("/api/does-not-exist"), 404, "not_found")
    err(api.post("/api/does-not-exist", {}), 404, "not_found")


def test_unexpected_exceptions_become_generic_500(api: Any, state: Any, err: Any, monkeypatch: Any) -> None:
    def boom() -> Any:
        raise RuntimeError(f"database password=hunter2 token {state.auth.token}")

    monkeypatch.setattr(state.workspaces, "list", boom)
    e = err(api.get("/api/workspaces"), 500, "internal")
    assert "hunter2" not in str(e) and state.auth.token not in str(e)
    assert e["message"] == "Internal server error"


def test_read_only_workspace_refuses_writes(api: Any, tmp_path: Path, err: Any) -> None:
    from orange_core.workspace import init_workspace

    ws = init_workspace(tmp_path / "newer", name="Newer", git=False)
    ws.close()
    toml = tmp_path / "newer" / "orange.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8").replace("schema_version = 1", "schema_version = 99"),
        encoding="utf-8",
    )
    opened = api.post("/api/workspaces", {"path": str(tmp_path / "newer"), "init": False})
    assert opened.status_code == 200
    assert opened.json()["read_only"] is True
    assert opened.json()["read_only_reason"] == "schema"
    wid = opened.json()["id"]
    summary = api.get(f"/api/workspaces/{wid}")
    assert summary.status_code == 200 and summary.json()["read_only"] is True
    assert summary.json()["read_only_reason"] == "schema"
    listed = {w["id"]: w for w in api.get("/api/workspaces").json()["items"]}
    assert listed[wid]["read_only_reason"] == "schema"
    err(api.post(f"/api/workspaces/{wid}/points", {"idea": "x"}), 423, "workspace.read_only")
    doctor = api.get("/api/doctor", params={"workspace": wid}).json()
    schema = next(c for c in doctor["checks"] if c["id"] == "schema")
    assert schema["status"] == "error"


def test_read_only_reason_events(api: Any, ws_id: str, ow: Any) -> None:
    """A newer event log (not orange.toml) makes the workspace read-only with reason ``events``."""
    import json

    from orange_core.clock import utcnow
    from orange_core.events.envelope import ENVELOPE_VERSION

    ws = ow.workspace
    assert api.get(f"/api/workspaces/{ws_id}").json()["read_only_reason"] is None
    path = sorted((ws.root / ".orange" / "events").glob("*.jsonl"))[-1]
    seq = ws.events.last_seq + 1
    line = json.dumps(
        {
            "v": ENVELOPE_VERSION + 1,
            "seq": seq,
            "id": f"evt_newer_{seq}",
            "ts": utcnow().isoformat(),
            "type": "point.pinned",
            "actor": {"kind": "system", "id": "test"},
            "data": {},
        }
    )
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    ws.refresh()
    summary = api.get(f"/api/workspaces/{ws_id}").json()
    assert summary["read_only"] is True
    assert summary["read_only_reason"] == "events"
    listed = {w["id"]: w for w in api.get("/api/workspaces").json()["items"]}
    assert listed[ws_id]["read_only_reason"] == "events"
