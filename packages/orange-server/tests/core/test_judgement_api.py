"""``GET …/judgement``, "do not pass on" and the question whose an imported project's reasons are."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from orange_core.archive import export_workspace, import_workspace
from orange_core.events import Actor
from orange_core.explore.judgement import researcher_notes
from orange_core.points import PointService
from orange_core.workspace import init_workspace


def _archived(api: Any, ws: str, title: str, reason: str | None) -> str:
    point = api.post(f"/api/workspaces/{ws}/points", {"idea": title}).json()
    body = {"revision": point["revision"], "reason": reason}
    response = api.post(f"/api/workspaces/{ws}/points/{point['id']}/archive", body)
    assert response.status_code == 200, response.text
    return point["id"]


def test_what_is_passed_on_and_what_is_not(api: Any, ws_id: str, ow: Any, err: Any) -> None:
    from orange_core.clock import utcnow

    url = f"/api/workspaces/{ws_id}/judgement"
    empty = {"enabled": True, "passed_on": {"lines": [], "count": 0, "left_out": 0}, "withheld": [], "imported": None}
    assert api.get(url).json() == empty
    api.patch(f"/api/workspaces/{ws_id}/config", {"points": {"verify_mode": "manual"}})
    first = _archived(api, ws_id, "First idea", "Already done by others")
    second = _archived(api, ws_id, "Second idea", "Not my direction")
    _archived(api, ws_id, "Third idea", None)

    view = api.get(url).json()
    assert [line["ids"] for line in view["passed_on"]["lines"]] == [[second], [first]]
    assert view["passed_on"]["count"] == 2 and view["imported"] is None
    sent = researcher_notes(ow.workspace.state, utcnow()).text
    assert "\n".join(line["text"] for line in view["passed_on"]["lines"]) == sent

    view = api.post(f"{url}:withhold", {"ids": [first], "withheld": True}).json()
    assert [line["ids"] for line in view["passed_on"]["lines"]] == [[second]]
    assert [line["ids"] for line in view["withheld"]] == [[first]]
    assert "Already done by others" in view["withheld"][0]["text"]
    detail = api.get(f"/api/workspaces/{ws_id}/points/{first}").json()
    assert detail["note_withheld"] is True and detail["archive_reason"] == "Already done by others"
    event = [e for e in ow.workspace.events.iter_events() if e.type == "point.note_withheld"][-1]
    assert event.actor.kind == "user" and event.actor.id == "cli"
    assert api.post(f"{url}:withhold", {"ids": [first], "withheld": False}).json()["withheld"] == []

    err(api.post(f"{url}:withhold", {"ids": ["P0099"], "withheld": True}), 404, "point.not_found")
    for bad in ({"ids": [], "withheld": True}, {"ids": [first]}, {"ids": [first], "withheld": "yes"}):
        assert api.post(f"{url}:withhold", bad).status_code == 422
    # nothing to answer in a project that was not imported
    assert api.post(f"{url}:claim", {"mine": False}).json()["imported"] is None
    assert api.post(f"{url}:claim", {}).status_code == 422

    api.patch(f"/api/workspaces/{ws_id}/config", {"explore": {"use_my_reasons": False}})
    view = api.get(url).json()
    assert view["enabled"] is False and view["passed_on"]["count"] == 2


def test_whose_the_imported_reasons_are(api: Any, tmp_path: Path) -> None:
    theirs = init_workspace(tmp_path / "theirs", name="theirs", git=False, register=False)
    points = PointService(theirs)
    points.archive(points.create_candidate(title="Theirs", problem="p", hypothesis="h").id, "a colleague's reason", actor=Actor.user())
    theirs.close()
    export_workspace(tmp_path / "theirs", tmp_path / "a.orange.zip")
    import_workspace(tmp_path / "a.orange.zip", tmp_path / "mine")
    opened = api.post("/api/workspaces", {"path": str(tmp_path / "mine")})
    assert opened.status_code in (200, 201), opened.text
    url = f"/api/workspaces/{opened.json()['id']}/judgement"
    view = api.get(url).json()
    assert view["imported"] == {"reasons": 1, "mine": None} and view["passed_on"]["count"] == 0
    view = api.post(f"{url}:claim", {"mine": True}).json()
    assert view["imported"] == {"reasons": 1, "mine": True} and view["passed_on"]["count"] == 1
    view = api.post(f"{url}:claim", {"mine": False}).json()
    assert view["imported"] == {"reasons": 1, "mine": False} and view["passed_on"]["count"] == 0
