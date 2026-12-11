"""``orange doctor`` reports an event log written by a newer Orange (gap D, ``doctor.events_newer``)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from orange_core.clock import utcnow
from orange_core.events.envelope import ENVELOPE_VERSION


def _append_newer(root: Path, seq: int) -> None:
    events = root / ".orange" / "events"
    path = sorted(events.glob("*.jsonl"))[-1]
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


def test_doctor_reports_a_newer_event_log(api: Any, ws_id: str, ow: Any) -> None:
    ws = ow.workspace
    _append_newer(ws.root, ws.events.last_seq + 1)
    ws.refresh()
    assert ws.read_only and ws.read_only_reason == "events"
    checks = {c["id"]: c for c in api.get("/api/doctor", params={"workspace": ws_id}).json()["checks"]}
    assert checks["events"]["status"] == "error"
    assert checks["events"]["code"] == "doctor.events_newer"
    assert checks["events"]["details"]["event_version"] == ENVELOPE_VERSION + 1
    assert checks["events"]["details"]["supported_event_version"] == ENVELOPE_VERSION
    assert "schema" not in checks or checks["schema"]["status"] != "error"


def test_doctor_normal_workspace_has_no_events_error(api: Any, ws_id: str) -> None:
    checks = {c["id"]: c for c in api.get("/api/doctor", params={"workspace": ws_id}).json()["checks"]}
    assert "events" not in checks
    assert checks["schema"]["status"] == "ok"
