"""The point detail lists the non-blocking assumptions Orange recorded for it, with their basis (plan §5.6)."""

from __future__ import annotations

from typing import Any


def test_point_detail_lists_assumptions(api: Any, ws_id: str, ow: Any) -> None:
    created = api.post(f"/api/workspaces/{ws_id}/points", {"idea": "Graph surrogates for crack growth"})
    assert created.status_code == 201, created.text
    pid = created.json()["id"]
    assert created.json()["assumptions"] == []
    ow.questions.record_assumption(
        "Report results over 3 seeds.",
        "default_param",
        {"kind": "config", "ref": "mve.wall_clock_hours"},
        point_id=pid,
        recorded_by="explorer",
    )
    detail = api.get(f"/api/workspaces/{ws_id}/points/{pid}").json()
    [a] = detail["assumptions"]
    assert a["text"] == "Report results over 3 seeds." and a["category"] == "default_param"
    assert a["basis"] == {"kind": "config", "ref": "mve.wall_clock_hours", "quote": None}
    assert a["recorded_by"] == "explorer" and a["id"].startswith("A")
