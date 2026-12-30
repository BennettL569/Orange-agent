"""Research-point endpoints: list / detail / add / edit / actions / sync / experiment evidence."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from orange_core.events import Actor
from orange_core.shared_types import RigorItem


def _judges(values: list[float]) -> list[dict[str, Any]]:
    families = ["gpt", "claude", "qwen"]
    return [
        {"model": f"p{i}:m{i}", "family": families[i % 3], "value": v, "rationale": "r"}
        for i, v in enumerate(values)
    ]


def _scores(spread: bool = False) -> dict[str, Any]:
    out = {}
    for dim in ("N", "S", "F", "V", "C"):
        values = [1.0, 3.0, 4.0] if (spread and dim == "N") else [3.0, 3.5, 4.0]
        out[dim] = {"value": 0, "evidence": [f"evidence for {dim}"], "judges": _judges(values)}
    return out


@pytest.fixture
def manual(api: Any, ws_id: str) -> str:
    response = api.patch(f"/api/workspaces/{ws_id}/config", {"points": {"verify_mode": "manual"}})
    assert response.status_code == 200, response.text
    return ws_id


def _make_verified(ow: Any, title: str = "Verified idea") -> str:
    svc = ow.points
    pid = svc.add_user_point(title, actor=Actor.user()).id
    svc.transition(pid, "request_verify")
    svc.transition(pid, "start_verify")
    svc.finish_verification(pid, "verified", evidence_type="experiment")
    return pid


def test_add_and_get_point(api: Any, manual: str) -> None:
    created = api.post(
        f"/api/workspaces/{manual}/points",
        {
            "idea": "Physics-informed operator for crack growth",
            "hypothesis": "It beats FEM surrogates",
            "papers": ["doi:10.1/x"],
            "venue": "tier/ccf-a-ai-ml-conf",
        },
    )
    assert created.status_code == 201, created.text
    point = created.json()
    assert point["id"] == "P0001"
    assert point["origin"] == "user"
    assert point["status"] == "unverified"
    assert point["revision"] == 1
    assert point["primary_target"] == "tier/ccf-a-ai-ml-conf"
    assert point["composite"] is None
    assert point["legacy_scores"] is False
    assert point["needs_human_review"] is False
    assert point["highest_target"] is None
    assert point["flags"]["needs_input"] is False
    assert point["user_inputs"]["papers"] == ["doi:10.1/x"]
    detail = api.get(f"/api/workspaces/{manual}/points/P0001").json()
    assert detail["title"] == point["title"]
    assert detail["history"][0]["action"] == "create"


def test_auto_mode_queues_user_points(api: Any, ws_id: str) -> None:
    point = api.post(f"/api/workspaces/{ws_id}/points", {"idea": "Auto queued"}).json()
    assert point["status"] == "queued"


def test_add_point_validation(api: Any, ws_id: str, err: Any) -> None:
    err(api.post(f"/api/workspaces/{ws_id}/points", {"idea": ""}), 422, "validation_failed")
    err(api.post(f"/api/workspaces/{ws_id}/points", {"idea": "   "}), 422, "validation_failed")
    err(api.post(f"/api/workspaces/{ws_id}/points", {}), 422, "validation_failed")


def test_list_filters_and_review_flag(api: Any, manual: str, ow: Any) -> None:
    ow.points.create_candidate({"title": "Agent idea"}, scores=_scores(spread=True))
    ow.points.create_candidate({"title": "Calm idea"}, scores=_scores())
    api.post(f"/api/workspaces/{manual}/points", {"idea": "User idea"})
    rows = api.get(f"/api/workspaces/{manual}/points").json()["items"]
    assert {r["id"] for r in rows} == {"P0001", "P0002", "P0003"}
    by_id = {r["id"]: r for r in rows}
    assert by_id["P0001"]["needs_human_review"] is True
    assert by_id["P0002"]["needs_human_review"] is False
    assert by_id["P0002"]["primary_score"] is not None
    for key in ("primary_target", "passes_gates", "best_target", "needs_input", "paused", "revision"):
        assert key in by_id["P0003"]

    only_user = api.get(f"/api/workspaces/{manual}/points", params={"origin": "user"}).json()["items"]
    assert [r["id"] for r in only_user] == ["P0003"]
    candidates = api.get(f"/api/workspaces/{manual}/points", params={"status": "candidate"}).json()["items"]
    assert {r["id"] for r in candidates} == {"P0001", "P0002"}
    both = api.get(
        f"/api/workspaces/{manual}/points", params=[("status", "candidate"), ("status", "unverified")]
    )
    assert len(both.json()["items"]) == 3
    comma = api.get(f"/api/workspaces/{manual}/points", params={"status": "candidate,unverified"})
    assert len(comma.json()["items"]) == 3

    detail = api.get(f"/api/workspaces/{manual}/points/P0001").json()
    assert detail["needs_human_review"] is True
    assert detail["scores"]["N"]["needs_human_review"] is True
    assert detail["composite"] is not None


def test_list_hides_archived_unless_asked(api: Any, manual: str) -> None:
    p = api.post(f"/api/workspaces/{manual}/points", {"idea": "To archive"}).json()
    archived = api.post(
        f"/api/workspaces/{manual}/points/{p['id']}/archive", {"revision": p["revision"], "reason": "dup"}
    )
    assert archived.status_code == 200, archived.text
    assert archived.json()["status"] == "archived"
    assert api.get(f"/api/workspaces/{manual}/points").json()["items"] == []
    rows = api.get(f"/api/workspaces/{manual}/points", params={"archived": "true"}).json()["items"]
    assert [r["id"] for r in rows] == [p["id"]]
    restored = api.post(
        f"/api/workspaces/{manual}/points/{p['id']}/restore", {"revision": archived.json()["revision"]}
    )
    assert restored.json()["status"] == "unverified"


def test_unknown_status_filter(api: Any, ws_id: str, err: Any) -> None:
    err(api.get(f"/api/workspaces/{ws_id}/points", params={"status": "bogus"}), 422, "validation_failed")


def test_point_not_found(api: Any, ws_id: str, err: Any) -> None:
    err(api.get(f"/api/workspaces/{ws_id}/points/P0099"), 404, "point.not_found")
    err(api.post(f"/api/workspaces/{ws_id}/points/P0099/pin", {"revision": 1}), 404, "point.not_found")


def test_edit_with_revision(api: Any, manual: str, err: Any) -> None:
    p = api.post(f"/api/workspaces/{manual}/points", {"idea": "Editable"}).json()
    edited = api.patch(
        f"/api/workspaces/{manual}/points/{p['id']}",
        {"revision": p["revision"], "patch": {"title": "New title"}},
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["title"] == "New title"
    assert edited.json()["revision"] == p["revision"] + 1
    # flat form
    flat = api.patch(
        f"/api/workspaces/{manual}/points/{p['id']}", {"revision": edited.json()["revision"], "method": "FNO"}
    )
    assert flat.json()["method"] == "FNO"
    # stale revision → 409 conflict
    e = err(
        api.patch(
            f"/api/workspaces/{manual}/points/{p['id']}", {"revision": p["revision"], "patch": {"title": "x"}}
        ),
        409,
        "conflict",
    )
    assert e["details"]["revision"] == flat.json()["revision"]
    err(
        api.patch(f"/api/workspaces/{manual}/points/{p['id']}", {"patch": {"title": "x"}}),
        422,
        "validation_failed",
    )
    err(
        api.patch(
            f"/api/workspaces/{manual}/points/{p['id']}",
            {"revision": flat.json()["revision"], "patch": {"status": "verified"}},
        ),
        422,
        "point.field_not_editable",
    )


def test_verify_maps_to_core_actions(api: Any, manual: str, ow: Any, err: Any) -> None:
    user = api.post(f"/api/workspaces/{manual}/points", {"idea": "Verify me"}).json()
    queued = api.post(f"/api/workspaces/{manual}/points/{user['id']}/verify", {"revision": user["revision"]})
    assert queued.status_code == 200, queued.text
    assert queued.json()["status"] == "queued"
    assert queued.json()["history"][-1]["action"] == "request_verify"
    # already queued: unchanged
    again = api.post(
        f"/api/workspaces/{manual}/points/{user['id']}/verify", {"revision": queued.json()["revision"]}
    )
    assert again.json()["revision"] == queued.json()["revision"]

    cand = ow.points.create_candidate({"title": "Candidate"}, scores=_scores())
    enq = api.post(f"/api/workspaces/{manual}/points/{cand.id}/verify", {"revision": cand.revision})
    assert enq.json()["status"] == "queued"
    assert enq.json()["history"][-1]["action"] == "enqueue"

    verified = _make_verified(ow)
    e = err(
        api.post(f"/api/workspaces/{manual}/points/{verified}/verify", {}), 409, "point.invalid_transition"
    )
    # a conclusion nothing invalidated is not re-verified; the reason says what would allow it
    assert e["details"]["reason"] == "not_stale"
    ow.points.mark_stale("direction_changed")
    rechecked = api.post(f"/api/workspaces/{manual}/points/{verified}/verify", {})
    assert rechecked.status_code == 200, rechecked.text
    assert rechecked.json()["status"] == "queued"
    assert rechecked.json()["history"][-1]["action"] == "recheck"


def test_pause_resume_and_verify_while_paused(api: Any, manual: str, ow: Any, err: Any) -> None:
    p = api.post(f"/api/workspaces/{manual}/points", {"idea": "Pause me"}).json()
    paused = api.post(
        f"/api/workspaces/{manual}/points/{p['id']}/pause", {"revision": p["revision"], "reason": "later"}
    )
    assert paused.json()["flags"]["paused"] is True
    # the core queues a paused point (only start_verify is gated by the flag)
    queued = api.post(
        f"/api/workspaces/{manual}/points/{p['id']}/verify", {"revision": paused.json()["revision"]}
    )
    assert queued.json()["status"] == "queued"
    assert queued.json()["flags"]["paused"] is True
    e = err(
        api.post(
            f"/api/workspaces/{manual}/points/{p['id']}/select", {"revision": queued.json()["revision"]}
        ),
        409,
        "point.invalid_transition",
    )
    assert e["details"]["reason"] == "not_allowed"
    resumed = api.post(
        f"/api/workspaces/{manual}/points/{p['id']}/resume", {"revision": queued.json()["revision"]}
    )
    assert resumed.json()["flags"]["paused"] is False


def test_select_needs_confirmation_and_primary_venue(api: Any, manual: str, ow: Any, err: Any) -> None:
    pid = _make_verified(ow)
    rev = ow.points.get(pid).revision
    e = err(
        api.post(f"/api/workspaces/{manual}/points/{pid}/select", {"revision": rev}),
        409,
        "point.invalid_transition",
    )
    assert e["details"]["reason"] == "direction_not_confirmed"
    e = err(
        api.post(
            f"/api/workspaces/{manual}/points/{pid}/select", {"revision": rev, "direction_confirmed": True}
        ),
        409,
        "point.invalid_transition",
    )
    assert e["details"]["reason"] == "primary_venue_missing"
    ok = api.post(
        f"/api/workspaces/{manual}/points/{pid}/select",
        {"revision": rev, "direction_confirmed": True, "primary_venue": "ccf-b"},
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "selected"
    assert ok.json()["primary_venue"] == "ccf-b"
    assert ok.json()["primary_target"] == "ccf-b"


def test_stale_revision_is_conflict_for_every_action(api: Any, manual: str, err: Any) -> None:
    p = api.post(f"/api/workspaces/{manual}/points", {"idea": "Racy"}).json()
    pinned = api.post(f"/api/workspaces/{manual}/points/{p['id']}/pin", {"revision": p["revision"]})
    assert pinned.json()["pinned"] is True
    for action in ("verify", "select", "archive", "pin", "unpin", "pause", "resume"):
        e = err(
            api.post(f"/api/workspaces/{manual}/points/{p['id']}/{action}", {"revision": p["revision"]}),
            409,
            "conflict",
        )
        assert e["details"]["expected_revision"] == p["revision"]
    unpinned = api.post(
        f"/api/workspaces/{manual}/points/{p['id']}/unpin", {"revision": pinned.json()["revision"]}
    )
    assert unpinned.json()["pinned"] is False


def test_unknown_action(api: Any, ws_id: str, err: Any) -> None:
    p = api.post(f"/api/workspaces/{ws_id}/points", {"idea": "x"}).json()
    e = err(
        api.post(f"/api/workspaces/{ws_id}/points/{p['id']}/explode", {"revision": p["revision"]}),
        422,
        "validation_failed",
    )
    assert "verify" in e["details"]["allowed"]


def test_sync_view(api: Any, manual: str, ow: Any) -> None:
    from orange_core.points.views import write_views

    p = api.post(f"/api/workspaces/{manual}/points", {"idea": "Viewable"}).json()
    write_views(ow.workspace, p["id"], force=True)
    synced = api.post(f"/api/workspaces/{manual}/points/{p['id']}/sync")
    assert synced.status_code == 200, synced.text
    body = synced.json()
    assert body["result"]["point_id"] == p["id"]
    assert body["result"]["conflicts"] == []
    assert body["point"]["id"] == p["id"]


# --- experiment evidence (design §8.1, test 24) -----------------------------------------------------


def _import_run(ow: Any, tmp_path: Path, name: str, value: float, seed: int, point_id: str) -> str:
    src = tmp_path / name
    src.mkdir(parents=True, exist_ok=True)
    (src / "run.json").write_text(json.dumps({"exit_code": 0}), encoding="utf-8")
    (src / "metrics.jsonl").write_text(
        json.dumps({"name": "acc", "value": value, "seed": seed}) + "\n", encoding="utf-8"
    )
    (src / "stdout.log").write_text(f"run {name}\n", encoding="utf-8")
    return str(ow.experiments.import_run(src, point_id=point_id).run.id)


def _evidence_body(ow: Any, tmp_path: Path, pid: str, tag: str = "ev", **over: Any) -> dict[str, Any]:
    mids = [_import_run(ow, tmp_path, f"{tag}-m{i}", 0.9 + 0.05 * i, i, pid) for i in range(1, 4)]
    bids = [_import_run(ow, tmp_path, f"{tag}-b{i}", 0.5 + 0.05 * i, i, pid) for i in range(1, 4)]
    body: dict[str, Any] = {
        "metric": "acc",
        "better": "higher",
        "method": mids,
        "baseline": bids,
        "rigor": {item.value: True for item in RigorItem},
    }
    body.update(over)
    return body


def _scored_verified(ow: Any) -> str:
    pid = _make_verified(ow)
    ow.points.record_scores(pid, _scores())
    return pid


def test_evidence_dry_run_writes_nothing_and_works_read_only(
    api: Any, manual: str, ow: Any, tmp_path: Path
) -> None:
    pid = _scored_verified(ow)
    rev = ow.points.get(pid).revision
    url = f"/api/workspaces/{manual}/points/{pid}/evidence"
    body = _evidence_body(ow, tmp_path, pid)
    r = api.post(url, {**body, "dry_run": True, "revision": 999})  # revision ignored on a dry run
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["dry_run"] is True
    assert out["evidence"]["e_score"] == 3 and out["passes"] is True
    assert out["status"] == {"from": "verified", "to": "verified"}
    assert out["conclusion"]["value"] in {"recommend", "doable_with_gaps", "not_recommended"}
    assert set(out["assessment"]) == {"targets", "planned", "reason"}
    assert ow.points.get(pid).revision == rev
    assert ow.points.get(pid).experiment_evidence is None
    # read-only: the preview still works, the real call is refused
    ow.workspace.read_only = True
    try:
        assert api.post(url, {**body, "dry_run": True}).status_code == 200
        assert api.post(url, body).status_code == 423
    finally:
        ow.workspace.read_only = False
    assert ow.points.get(pid).experiment_evidence is None


def test_evidence_record_returns_detail_and_assessment(
    api: Any, manual: str, ow: Any, tmp_path: Path
) -> None:
    pid = _scored_verified(ow)
    rev = ow.points.get(pid).revision
    body = _evidence_body(ow, tmp_path, pid)
    r = api.post(f"/api/workspaces/{manual}/points/{pid}/evidence", {**body, "revision": rev})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["experiment_evidence"]["e_score"] == 3
    assert out["experiment_evidence"]["valid"] is True and out["experiment_evidence"]["passes"] is True
    assert out["scores"]["E"]["value"] == 3.0
    assert out["evidence_type"] == "experiment"
    assert out["revision"] == rev + 1
    # no job host in this app: a planned assessment cannot start here
    assert set(out["assessment"]) == {"targets", "planned", "reason"}
    assert out["assessment"]["planned"] is False
    # the detail route carries the computed flags too
    detail = api.get(f"/api/workspaces/{manual}/points/{pid}").json()
    assert detail["experiment_evidence"]["valid"] is True and detail["experiment_evidence"]["passes"] is True


def test_evidence_route_is_not_swallowed_by_the_action_route(
    api: Any, manual: str, ow: Any, tmp_path: Path, err: Any
) -> None:
    pid = _scored_verified(ow)
    body = _evidence_body(ow, tmp_path, pid, tag="route")
    r = api.post(f"/api/workspaces/{manual}/points/{pid}/evidence", {**body, "dry_run": True})
    assert r.status_code == 200, r.text  # not the generic action route's 422 "unknown action"
    e = err(api.post(f"/api/workspaces/{manual}/points/{pid}/explode", {}), 422, "validation_failed")
    assert "verify" in e["details"]["allowed"]


def test_evidence_error_codes(api: Any, manual: str, ow: Any, tmp_path: Path, err: Any) -> None:
    pid = _scored_verified(ow)
    url = f"/api/workspaces/{manual}/points/{pid}/evidence"
    body = _evidence_body(ow, tmp_path, pid, tag="err")
    err(api.post(url, {**body, "metric": "nope"}), 422, "point.evidence_metric_unknown")
    err(api.post(url, {**body, "rigor": {"bogus": True}}), 422, "validation_failed")
    err(api.post(url, {**body, "method": []}), 422, "validation_failed")
    e = err(api.post(url, {**body, "method": ["R9999"]}), 422, "point.evidence_runs_refused")
    assert {"run": "R9999", "reason": "not_found"} in e["details"]["runs"]
    other = ow.points.add_user_point("another idea", actor=Actor.user()).id
    rid = _import_run(ow, tmp_path, "other-run", 0.9, 1, other)
    e = err(api.post(url, {**body, "method": [rid]}), 422, "point.evidence_runs_refused")
    assert {"run": rid, "reason": "other_point"} in e["details"]["runs"]
    err(api.post(url, {**body, "revision": 999}), 409, "conflict")
    # an ambiguous split
    multi = tmp_path / "multi"
    multi.mkdir()
    (multi / "run.json").write_text(json.dumps({"exit_code": 0}), encoding="utf-8")
    (multi / "metrics.jsonl").write_text(
        json.dumps({"name": "acc", "value": 0.9, "seed": 1, "split": "test"})
        + "\n"
        + json.dumps({"name": "acc", "value": 0.8, "seed": 2, "split": "dev"})
        + "\n",
        encoding="utf-8",
    )
    (multi / "stdout.log").write_text("multi\n", encoding="utf-8")
    mrid = str(ow.experiments.import_run(multi, point_id=pid).run.id)
    bid = _import_run(ow, tmp_path, "base-for-split", 0.5, 1, pid)
    e = err(
        api.post(url, {"metric": "acc", "better": "higher", "method": [mrid], "baseline": [bid]}),
        422,
        "point.evidence_split_ambiguous",
    )
    assert e["details"]["splits"] == ["", "dev", "test"]  # the baseline has no split
    # a status that cannot record
    draft = ow.points.add_user_point("a draft idea", draft=True, actor=Actor.user()).id
    dbody = _evidence_body(ow, tmp_path, draft, tag="draft")
    e = err(api.post(f"/api/workspaces/{manual}/points/{draft}/evidence", dbody), 409, "point.evidence_refused")
    assert e["details"]["reason"] == "draft"


def test_list_and_detail_expose_revision_pending_and_verify_allows_recheck(
    api: Any, manual: str, ow: Any, err: Any
) -> None:
    from datetime import UTC, datetime

    pid = ow.points.create_candidate({"title": "Revisable idea"}, scores=_scores()).id
    ow.points.transition(pid, "enqueue")
    ow.points.transition(pid, "start_verify")
    ow.points.finish_verification(pid, "rejected", evidence_type="reasoning")

    detail = api.get(f"/api/workspaces/{manual}/points/{pid}").json()
    assert detail["revision_pending"] is False
    assert detail["can_revise"] is False  # no failed review stored
    rows = api.get(f"/api/workspaces/{manual}/points").json()["items"]
    assert next(r for r in rows if r["id"] == pid)["revision_pending"] is False
    # Non-stale rejected without pending revision cannot be rechecked
    e = err(
        api.post(f"/api/workspaces/{manual}/points/{pid}/verify", {"revision": detail["revision"]}),
        409,
        "point.invalid_transition",
    )
    assert e["details"]["reason"] == "not_stale"

    # Record a card revision after finish_verify -> revision_pending becomes True on list & detail
    ow.points.update_fields(
        pid,
        {
            "title": "Revised idea",
            "revisions": [
                {
                    "previous": {"title": "Revisable idea"},
                    "reviews": [],
                    "changes": [{"objection": "gap", "response": "filled"}],
                    "model": "demo:m",
                    "ts": datetime(2026, 12, 28, tzinfo=UTC).isoformat(),
                }
            ],
        },
        actor=Actor.agent("explorer"),
    )
    detail2 = api.get(f"/api/workspaces/{manual}/points/{pid}").json()
    assert detail2["revision_pending"] is True and detail2["check_outdated"] is True
    assert detail2["can_revise"] is False
    assert detail2["flags"]["stale"] is False
    rows2 = api.get(f"/api/workspaces/{manual}/points").json()["items"]
    row2 = next(r for r in rows2 if r["id"] == pid)
    assert row2["revision_pending"] is True and row2["check_outdated"] is True

    queued = api.post(f"/api/workspaces/{manual}/points/{pid}/verify", {"revision": detail2["revision"]})
    assert queued.status_code == 200, queued.text
    assert queued.json()["status"] == "queued"
