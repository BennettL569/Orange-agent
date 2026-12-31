"""Point lifecycle over REST (p03): work stages after ``selected``, purge from the archive, the review of
a disputed score, a point paused by its own budget, and points flagged stale by a change of
``orange.toml`` (PATCH, reload, and hand edits the server picks up by itself)."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from orange_core.events import Actor
from orange_core.points import card_digest
from orange_core.points.views import views_dir

PANEL = (("openai:gpt-5", "openai"), ("anthropic:claude", "anthropic"), ("deepseek:v3", "deepseek"))


def _panel(values: tuple[float, float, float]) -> dict[str, Any]:
    return {
        "value": sum(values) / 3,
        "evidence": ["doi:10.1/x"],
        "judges": [{"model": m, "family": f, "value": v, "rationale": f"r{i}"} for i, ((m, f), v) in enumerate(zip(PANEL, values, strict=True))],
    }


GOOD = {d: _panel((4, 4, 4)) for d in "NSFVC"}


@pytest.fixture
def manual(api: Any, ws_id: str) -> str:
    response = api.patch(f"/api/workspaces/{ws_id}/config", {"points": {"verify_mode": "manual"}})
    assert response.status_code == 200, response.text
    return ws_id


def _verified(ow: Any, title: str = "Verified idea") -> str:
    svc = ow.points
    pid = svc.add_user_point(title, actor=Actor.user()).id
    svc.transition(pid, "request_verify")
    svc.transition(pid, "start_verify")
    svc.finish_verification(pid, "verified", evidence_type="experiment")
    return pid


def _selected(api: Any, ws: str, ow: Any) -> dict[str, Any]:
    pid = _verified(ow)
    rev = ow.points.get(pid).revision
    ok = api.post(
        f"/api/workspaces/{ws}/points/{pid}/select",
        {"revision": rev, "direction_confirmed": True, "primary_venue": "ccf-b"},
    )
    assert ok.status_code == 200, ok.text
    return ok.json()


def _act(api: Any, ws: str, point: dict[str, Any], action: str, **body: Any) -> Any:
    return api.post(f"/api/workspaces/{ws}/points/{point['id']}/{action}", {"revision": point["revision"], **body})


# --- work stages (plan §5.2: selected → in_progress(stage) → completed) ---------------------------------


def test_work_stages_start_change_and_complete(api: Any, manual: str, ow: Any, err: Any) -> None:
    point = _selected(api, manual, ow)
    started = _act(api, manual, point, "start_work")
    assert started.status_code == 200, started.text
    point = started.json()
    assert point["status"] == "in_progress" and point["stage"] == "planning"

    e = err(_act(api, manual, point, "advance_stage"), 409, "point.invalid_transition")
    assert e["details"]["reason"] == "stage_missing"
    e = err(_act(api, manual, point, "advance_stage", stage="planning"), 409, "point.invalid_transition")
    assert e["details"]["reason"] == "stage_unchanged"
    err(_act(api, manual, point, "advance_stage", stage="sideways"), 422, "validation_failed")

    # forward: stages may be skipped
    point = _act(api, manual, point, "advance_stage", stage="writing").json()
    assert point["stage"] == "writing" and point["status"] == "in_progress"
    # backward needs a reason
    e = err(_act(api, manual, point, "advance_stage", stage="experimenting"), 409, "point.invalid_transition")
    assert e["details"]["reason"] == "stage_backward_needs_reason"
    back = _act(api, manual, point, "advance_stage", stage="experimenting", reason="the baseline changed")
    assert back.status_code == 200, back.text
    assert back.json()["stage"] == "experimenting"
    assert back.json()["history"][-1]["reason"] == "the baseline changed"

    # a stale revision is a conflict, as for every action
    e = err(_act(api, manual, point, "complete"), 409, "conflict")
    assert e["details"]["expected_revision"] == point["revision"]

    done = _act(api, manual, back.json(), "complete")
    assert done.status_code == 200, done.text
    assert done.json()["status"] == "completed"
    e = err(_act(api, manual, done.json(), "start_work"), 409, "point.invalid_transition")


def test_start_work_in_a_given_stage_and_only_from_selected(api: Any, manual: str, ow: Any, err: Any) -> None:
    point = _selected(api, manual, ow)
    started = _act(api, manual, point, "start_work", stage="experimenting")
    assert started.json()["stage"] == "experimenting"
    other = api.post(f"/api/workspaces/{manual}/points", {"idea": "Not selected"}).json()
    err(_act(api, manual, other, "start_work"), 409, "point.invalid_transition")
    err(_act(api, manual, other, "complete"), 409, "point.invalid_transition")


# --- purge (plan §5.2: archived → deleted for good) ------------------------------------------------------


def test_purge_needs_confirmation_and_an_archived_point(api: Any, manual: str, ow: Any, err: Any) -> None:
    keep = api.post(f"/api/workspaces/{manual}/points", {"idea": "Keep me"}).json()
    err(_act(api, manual, keep, "purge", confirm=True), 409, "point.invalid_transition")

    gone = api.post(f"/api/workspaces/{manual}/points", {"idea": "Delete me"}).json()
    folder = views_dir(ow.workspace, ow.points.get(gone["id"]))
    assert folder.is_dir()
    archived = _act(api, manual, gone, "archive", reason="dead end").json()
    e = err(_act(api, manual, archived, "purge"), 422, "point.purge_not_confirmed")
    assert e["details"]["point_id"] == gone["id"]
    err(_act(api, manual, archived, "purge", confirm=True, revision=1), 409, "conflict")

    purged = _act(api, manual, archived, "purge", confirm=True)
    assert purged.status_code == 204 and purged.content == b""
    err(api.get(f"/api/workspaces/{manual}/points/{gone['id']}"), 404, "point.not_found")
    rows = api.get(f"/api/workspaces/{manual}/points", params={"archived": "true"}).json()["items"]
    assert [r["id"] for r in rows] == [keep["id"]]
    assert not folder.exists()
    # the history stays in the event log
    assert any(e.type == "point.purged" and e.subject == gone["id"] for e in ow.workspace.events.iter_events(0))


# --- the reason and the block of an archived point ---------------------------------------------------------


def test_archive_changes_an_archived_point(api: Any, manual: str, err: Any) -> None:
    point = api.post(f"/api/workspaces/{manual}/points", {"idea": "Another benchmark table"}).json()
    archived = _act(api, manual, point, "archive").json()
    assert (archived["archive_reason"], archived["negative_memory"]) == (None, False)
    refused = _act(api, manual, archived, "archive")
    err(refused, 409, "point.invalid_transition")
    assert refused.json()["error"]["details"]["reason"] == "already_archived"
    named = _act(api, manual, archived, "archive", reason="only a table").json()
    assert (named["archive_reason"], named["negative_memory"]) == ("only a table", False)
    assert named["archived_by_user"] is True and named["archive_reason_typed"] is True
    err(_act(api, manual, archived, "archive", reason="stale"), 409, "conflict")
    blocked = _act(api, manual, named, "archive", negative_memory=True).json()
    assert (blocked["archive_reason"], blocked["negative_memory"]) == ("only a table", True)
    assert blocked["status"] == "archived" and blocked["archived_from"] == "unverified"
    removed = _act(api, manual, blocked, "archive", reason="").json()
    assert (removed["archive_reason"], removed["negative_memory"]) == (None, True)
    assert removed["archive_reason_typed"] is False
    restored = _act(api, manual, removed, "restore").json()
    assert restored["status"] == "unverified" and restored["negative_memory"] is False
    assert restored["archived_by_user"] is False


def test_never_again_on_a_point_orange_archived(api: Any, manual: str, ow: Any) -> None:
    pid = ow.points.create_candidate(title="Aged", problem="p", hypothesis="h").id
    ow.points.archive(pid, "aged_out", negative_memory=True, actor=Actor.system("explore"))
    point = api.get(f"/api/workspaces/{manual}/points/{pid}").json()
    assert point["negative_memory"] is True and point["archived_by_user"] is False
    blocked = _act(api, manual, point, "archive", negative_memory=True).json()
    assert blocked["revision"] == point["revision"] + 1 and blocked["archived_by_user"] is True
    assert (blocked["archive_reason"], blocked["archive_reason_typed"]) == ("aged_out", False)


# --- score review (plan §5.3: judges more than 1 point apart) ------------------------------------------


def _disputed(ow: Any, dim: str = "C", title: str = "Disputed") -> str:
    return ow.points.create_candidate(title=title, problem="p", hypothesis="h", scores={**GOOD, dim: _panel((5, 1, 3))}).id


def test_review_a_disputed_score(api: Any, manual: str, ow: Any, err: Any) -> None:
    pid = _disputed(ow)
    point = api.get(f"/api/workspaces/{manual}/points/{pid}").json()
    assert point["scores"]["C"]["needs_human_review"] is True and point["needs_human_review"] is True
    url = f"/api/workspaces/{manual}/points/{pid}/scores/C/review"

    err(api.post(url, {"revision": point["revision"], "note": ""}), 422, "validation_failed")
    err(api.post(url, {"revision": point["revision"], "note": "   "}), 422, "validation_failed")
    err(api.post(url, {"revision": point["revision"], "note": "x", "value": 6}), 422, "validation_failed")
    err(api.post(url, {"revision": point["revision"] - 1, "note": "x"}), 409, "conflict")
    err(api.post(f"/api/workspaces/{manual}/points/{pid}/scores/X/review", {"note": "x"}), 422, "validation_failed")

    kept = api.post(url, {"revision": point["revision"], "note": "the metric is defined in the appendix"})
    assert kept.status_code == 200, kept.text
    score = kept.json()["scores"]["C"]
    assert score["value"] == pytest.approx(3.0) and score["needs_human_review"] is False
    assert score["human_review"]["note"] == "the metric is defined in the appendix"
    assert score["human_review"]["previous_value"] == pytest.approx(3.0)
    assert score["human_review"]["actor"]["kind"] == "user"
    assert kept.json()["needs_human_review"] is False
    assert [j["value"] for j in score["judges"]] == [5, 1, 3]  # the judges' record stays

    e = err(api.post(url, {"note": "again"}), 409, "point.score_review_refused")
    assert e["details"]["reason"] == "not_flagged"

    other = _disputed(ow, "S", "Other")
    set_value = api.post(f"/api/workspaces/{manual}/points/{other}/scores/S/review", {"value": 4.5, "note": "strong pull"})
    assert set_value.json()["scores"]["S"]["value"] == 4.5
    assert set_value.json()["scores"]["S"]["human_review"]["previous_value"] == pytest.approx(3.0)


def test_score_review_refusals(api: Any, manual: str, ow: Any, err: Any) -> None:
    plain = ow.points.create_candidate(title="Plain", problem="p", hypothesis="h", scores=GOOD).id
    e = err(api.post(f"/api/workspaces/{manual}/points/{plain}/scores/E/review", {"note": "x"}), 409, "point.score_review_refused")
    assert e["details"]["reason"] == "not_scored"
    legacy = _disputed(ow, "N", "Old rubric")
    ow.points.record_scores(legacy, {"N": _panel((5, 1, 3))}, rubric_version="rubric-0")
    e = err(api.post(f"/api/workspaces/{manual}/points/{legacy}/scores/N/review", {"note": "x"}), 409, "point.score_review_refused")
    assert e["details"]["reason"] == "legacy_scores"
    err(api.post(f"/api/workspaces/{manual}/points/P0999/scores/N/review", {"note": "x"}), 404, "point.not_found")


# --- a point paused by its own budget (plan §5.2 flag paused, §5.6) -----------------------------------


def test_point_paused_by_its_budget_resumes_after_a_raise(api: Any, manual: str, ow: Any, err: Any) -> None:
    pid = api.post(f"/api/workspaces/{manual}/points", {"idea": "Costly"}).json()["id"]
    ow.points.transition(pid, "request_verify")
    ow.budget.set_limit("point", pid, 0.0, actor=Actor.user())
    ow.points.set_flag(pid, "paused", True, "budget", actor=Actor.system("budget"))
    point = api.get(f"/api/workspaces/{manual}/points/{pid}").json()
    assert point["flags"]["paused"] is True and point["flags"]["paused_reason"] == "budget"

    e = err(_act(api, manual, point, "resume"), 409, "budget.point_exhausted")
    assert e["details"]["point_id"] == pid and e["details"]["limit"] == 0.0 and e["details"]["currency"]

    raised = api.post(f"/api/workspaces/{manual}/budget/raise", {"amount": 5, "scope": "point", "scope_id": pid})
    assert raised.status_code == 200, raised.text
    assert raised.json()["resumed_points"] == [pid]
    after = api.get(f"/api/workspaces/{manual}/points/{pid}").json()
    assert after["flags"]["paused"] is False and after["flags"]["paused_reason"] is None
    assert after["status"] == "queued"  # still waiting: the next verification takes it


def test_a_raise_does_not_resume_a_point_the_user_paused(api: Any, manual: str, ow: Any) -> None:
    point = api.post(f"/api/workspaces/{manual}/points", {"idea": "Paused by me"}).json()
    paused = _act(api, manual, point, "pause", reason="later").json()
    assert paused["flags"]["paused_reason"] == "later"
    ow.budget.set_limit("point", point["id"], 1.0, actor=Actor.user())
    raised = api.post(f"/api/workspaces/{manual}/budget/raise", {"amount": 5, "scope": "point", "scope_id": point["id"]})
    assert raised.json()["resumed_points"] == []
    assert api.get(f"/api/workspaces/{manual}/points/{point['id']}").json()["flags"]["paused"] is True
    resumed = _act(api, manual, paused, "resume")  # user pauses are lifted by the user at any time
    assert resumed.status_code == 200 and resumed.json()["flags"]["paused"] is False


# --- stale after a change of orange.toml (plan §5.1, §5.2) -------------------------------------------


def _stale(api: Any, ws: str, pid: str) -> list[str]:
    flags = api.get(f"/api/workspaces/{ws}/points/{pid}").json()["flags"]
    return list(flags["stale_reasons"]) if flags["stale"] else []


def _arrange(api: Any, ws: str, ow: Any) -> dict[str, str]:
    verified = _verified(ow)
    candidate = ow.points.create_candidate(title="Candidate", problem="p", hypothesis="h", scores=GOOD).id
    unverified = api.post(f"/api/workspaces/{ws}/points", {"idea": "Not verified"}).json()["id"]
    archived = _verified(ow, "Archived")
    ow.points.archive(archived, "dead end", actor=Actor.user())
    return {"verified": verified, "candidate": candidate, "unverified": unverified, "archived": archived}


def test_config_patch_flags_dependent_points_stale(api: Any, manual: str, ow: Any) -> None:
    ids = _arrange(api, manual, ow)
    targets = {"venues": {"targets": [{"id": "tier/ccf-a-ai-ml-conf", "priority": "primary"}]}}
    assert api.patch(f"/api/workspaces/{manual}/config", targets).status_code == 200
    assert _stale(api, manual, ids["verified"]) == ["targets_changed"]
    for key in ("candidate", "unverified", "archived"):
        assert _stale(api, manual, ids[key]) == [], key

    flagged = sum(1 for e in ow.workspace.events.iter_events(0) if e.type == "point.flagged")
    # same targets, another priority: verdicts stay valid
    reprio = {"venues": {"targets": [{"id": "tier/ccf-a-ai-ml-conf", "priority": "secondary"}]}}
    assert api.patch(f"/api/workspaces/{manual}/config", reprio).status_code == 200
    # a setting that does not invalidate a verification
    assert api.patch(f"/api/workspaces/{manual}/config", {"explore": {"top_k": 7}}).status_code == 200
    assert sum(1 for e in ow.workspace.events.iter_events(0) if e.type == "point.flagged") == flagged

    assert api.patch(f"/api/workspaces/{manual}/config", {"mve": {"gpu_hours": 4}}).status_code == 200
    assert _stale(api, manual, ids["verified"]) == ["targets_changed", "config_changed"]
    # a second change of the same kind does not repeat the reason
    assert api.patch(f"/api/workspaces/{manual}/config", {"venues": {"save_threshold": "meets"}}).status_code == 200
    assert _stale(api, manual, ids["verified"]) == ["targets_changed", "config_changed"]


def test_target_change_rewrites_the_venue_views(api: Any, manual: str, ow: Any) -> None:
    pid = _verified(ow)
    venue_md = views_dir(ow.workspace, ow.points.get(pid)) / "venue-fit.md"
    assert "ccf-a-ai-ml-conf" not in venue_md.read_text(encoding="utf-8")
    targets = {"venues": {"targets": [{"id": "tier/ccf-a-ai-ml-conf", "priority": "primary"}]}}
    assert api.patch(f"/api/workspaces/{manual}/config", targets).status_code == 200
    assert "tier/ccf-a-ai-ml-conf" in venue_md.read_text(encoding="utf-8")


def _wait_snapshot(ws_id: str, root: Any, prev_commit: str | None) -> list[Any]:
    import threading
    import time

    from orange_core.history import list_snapshots

    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        for thread in list(threading.enumerate()):
            if thread.name == f"orange-snapshot-{ws_id}":
                thread.join(timeout=2.0)
        _, items, _ = list_snapshots(root)
        if items and items[0].commit != prev_commit:
            # wait once more in case a second snapshot thread spawned right after
            for thread in list(threading.enumerate()):
                if thread.name == f"orange-snapshot-{ws_id}":
                    thread.join(timeout=2.0)
            return list_snapshots(root)[1]
        time.sleep(0.05)
    return list_snapshots(root)[1]


def test_target_change_makes_clean_snapshot_deterministically(
    api: Any, manual: str, ow: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Changing ``venues.targets`` via PATCH, config/reload, or automatic hand-edit pickup makes a
    snapshot whose commit contains both ``orange.toml`` and the rewritten ``venue-fit.md`` files
    (leaving ``git status`` clean) even when the views are rewritten long after the event."""
    import subprocess
    import time

    from orange_core.history import list_snapshots
    from orange_core.snapshots import snapshot

    pid = _verified(ow)
    root = ow.workspace.root
    venue_rel = str((views_dir(ow.workspace, ow.points.get(pid)) / "venue-fit.md").relative_to(root))
    assert snapshot(root, "Orange snapshot: baseline") in ("committed", "nothing")

    # everything that rewrites the views runs late: the config.changed event is out long before
    real_refresh = ow.points.refresh_conclusions

    def slow_refresh(*args: Any, **kwargs: Any) -> Any:
        time.sleep(0.5)
        return real_refresh(*args, **kwargs)

    monkeypatch.setattr(ow.points, "refresh_conclusions", slow_refresh)

    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=root, text=True).strip()

    # 1. PATCH /workspaces/{ws}/config
    before = list_snapshots(root)[1][0].commit
    targets = {"venues": {"targets": [{"id": "tier/ccf-a-ai-ml-conf", "priority": "primary"}]}}
    assert api.patch(f"/api/workspaces/{manual}/config", targets).status_code == 200
    items = _wait_snapshot(manual, root, before)
    assert items[0].commit != before
    assert items[0].reasons[0] == {"kind": "venue_targets"}
    files = set(git("show", "--pretty=", "--name-only", items[0].commit).splitlines())
    assert {"orange.toml", venue_rel} <= files, files
    assert git("status", "--porcelain") == ""

    # 2. Hand edit + POST /workspaces/{ws}/config/reload
    before = items[0].commit
    toml_path = root / "orange.toml"
    text = toml_path.read_text(encoding="utf-8")
    assert "tier/ccf-a-ai-ml-conf" in text
    toml_path.write_text(text.replace("tier/ccf-a-ai-ml-conf", "tier/ccf-b-ai-ml-conf"), encoding="utf-8")
    assert api.post(f"/api/workspaces/{manual}/config/reload").status_code == 200
    items = _wait_snapshot(manual, root, before)
    assert items[0].commit != before
    assert items[0].reasons[0] == {"kind": "venue_targets"}
    files = set(git("show", "--pretty=", "--name-only", items[0].commit).splitlines())
    assert {"orange.toml", venue_rel} <= files, files
    assert git("status", "--porcelain") == ""

    # 3. Hand edit picked up automatically by an ordinary GET request
    before = items[0].commit
    text = toml_path.read_text(encoding="utf-8")
    toml_path.write_text(text.replace("tier/ccf-b-ai-ml-conf", "tier/ccf-c-ai-ml-conf"), encoding="utf-8")
    assert api.get(f"/api/workspaces/{manual}/config").status_code == 200
    items = _wait_snapshot(manual, root, before)
    assert items[0].commit != before
    assert items[0].reasons[0] == {"kind": "venue_targets"}
    files = set(git("show", "--pretty=", "--name-only", items[0].commit).splitlines())
    assert {"orange.toml", venue_rel} <= files, files
    assert git("status", "--porcelain") == ""


def test_reload_reports_the_points_it_flagged(api: Any, manual: str, ow: Any) -> None:
    ids = _arrange(api, manual, ow)
    toml = ow.workspace.root / "orange.toml"
    toml.write_text(toml.read_text(encoding="utf-8").replace("gpu_hours = 1.0", "gpu_hours = 3.0"), encoding="utf-8")
    reloaded = api.post(f"/api/workspaces/{manual}/config/reload")
    assert reloaded.status_code == 200, reloaded.text
    body = reloaded.json()
    assert body["changed"] == ["mve.gpu_hours"] and body["stale_points"] == [ids["verified"]]
    assert body["config"]["mve"]["gpu_hours"] == 3.0
    assert _stale(api, manual, ids["verified"]) == ["config_changed"]


def test_hand_edits_are_picked_up_without_a_reload(
    api: Any, manual: str, ow: Any, caplog: pytest.LogCaptureFixture
) -> None:
    ids = _arrange(api, manual, ow)
    toml = ow.workspace.root / "orange.toml"
    good = toml.read_text(encoding="utf-8")
    toml.write_text(good.replace("gpu_hours = 1.0", "gpu_hours = 2.0"), encoding="utf-8")
    # any request of the workspace takes the edit in
    assert api.get(f"/api/workspaces/{manual}/config").json()["mve"]["gpu_hours"] == 2.0
    assert _stale(api, manual, ids["verified"]) == ["config_changed"]
    taken = [e for e in ow.workspace.events.iter_events(0) if e.type == "config.changed" and e.data.get("source") == "file"]
    assert len(taken) == 1 and taken[0].actor.kind == "system"
    # the same version of the file is not taken in twice
    events = len(list(ow.workspace.events.iter_events(0)))
    api.get(f"/api/workspaces/{manual}/config")
    api.get(f"/api/workspaces/{manual}/points")
    assert len(list(ow.workspace.events.iter_events(0))) == events

    # a broken file never breaks a request: the last valid settings stay, the problem is logged once
    toml.write_text(good.replace("[mve]", "[mve\n"), encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="orange_server.workspaces"):
        first = api.get(f"/api/workspaces/{manual}/config")
        second = api.get(f"/api/workspaces/{manual}/points")
    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["mve"]["gpu_hours"] == 2.0
    warnings = [r for r in caplog.records if "cannot be taken in" in r.getMessage()]
    assert len(warnings) == 1

    # fixed again: taken in on the next request
    toml.write_text(good.replace("gpu_hours = 1.0", "gpu_hours = 5.0"), encoding="utf-8")
    assert api.get(f"/api/workspaces/{manual}/config").json()["mve"]["gpu_hours"] == 5.0


# --- on-demand --revise and revisions audit trail (package revise-point) -------------------------------


def _rejected_agent_point(ow: Any, *, reviews: list[dict[str, Any]] | None = None, refuted: bool = False) -> str:
    pid = ow.points.create_candidate(
        title="Agent idea", problem="p", hypothesis="Old hyp", method="Old method", scores=GOOD
    ).id
    ow.points.transition(pid, "enqueue")
    ow.points.transition(pid, "start_verify")
    ow.points.finish_verification(
        pid,
        "rejected",
        evidence_type="reasoning",
        refuted_by={"key": "doi:10.1/prior", "title": "Prior", "verified": True} if refuted else None,
        reasoning_reviews=(
            reviews
            if reviews is not None
            else [
                {"model": "a:1", "family": "a", "passed": False, "rationale": "flaw 1"},
                {"model": "b:1", "family": "b", "passed": False, "rationale": "flaw 2"},
            ]
        ),
    )
    return pid


def test_point_verify_revise_action_refusals_and_revisions_in_response(
    api: Any, manual: str, ow: Any, err: Any
) -> None:
    # An earlier verdict can be checked again without editing the card.
    legacy = _rejected_agent_point(ow)
    old = api.get(f"/api/workspaces/{manual}/points/{legacy}").json()
    assert _act(api, manual, old, "verify").json()["status"] == "queued"

    # A current rejection still needs a stale flag or an explicit revision.
    pid = _rejected_agent_point(ow)
    ow.points.update_fields(pid, {"reasoning_check": {
        "rule": "defects-1", "outcome": "failed", "card_digest": card_digest(ow.points.get(pid)),
    }})
    point = api.get(f"/api/workspaces/{manual}/points/{pid}").json()
    assert point["status"] == "rejected" and point["revisions"] == []
    e = err(_act(api, manual, point, "verify"), 409, "point.invalid_transition")
    assert e["details"]["reason"] == "not_stale"

    queued = _act(api, manual, point, "verify", revise=True)
    assert queued.status_code == 200, queued.text
    assert queued.json()["status"] == "queued"

    # Store a revision and confirm GET /points/{pid} exposes it
    ow.points.update_fields(
        pid,
        {
            "hypothesis": "New hyp",
            "revisions": [
                {
                    "previous": {"hypothesis": "Old hyp"},
                    "reviews": [{"model": "a:1", "family": "a", "passed": False, "rationale": "flaw 1"}],
                    "changes": [{"objection": "flaw 1", "response": "fixed"}],
                    "model": "deepseek:v3",
                    "ts": "2026-12-27T12:00:00Z",
                }
            ],
        },
        actor=Actor.agent("explorer"),
    )
    fetched = api.get(f"/api/workspaces/{manual}/points/{pid}").json()
    assert len(fetched["revisions"]) == 1
    assert fetched["revisions"][0]["previous"] == {"hypothesis": "Old hyp"}
    assert fetched["revisions"][0]["changes"] == [{"objection": "flaw 1", "response": "fixed"}]

    # Refusals on POST /points/{pid}/verify {revise: true}
    user_pid = ow.points.add_user_point("User idea", actor=Actor.user()).id
    user_pt = api.get(f"/api/workspaces/{manual}/points/{user_pid}").json()
    e = err(_act(api, manual, user_pt, "verify", revise=True), 409, "point.revise_refused")
    assert e["details"]["reason"] == "user_origin"

    refuted_pid = _rejected_agent_point(ow, refuted=True)
    refuted_pt = api.get(f"/api/workspaces/{manual}/points/{refuted_pid}").json()
    e = err(_act(api, manual, refuted_pt, "verify", revise=True), 409, "point.revise_refused")
    assert e["details"]["reason"] == "hard_gate"

    no_fail_pid = _rejected_agent_point(
        ow,
        reviews=[
            {"model": "a:1", "family": "a", "passed": True, "rationale": "ok"},
            {"model": "b:1", "family": "b", "passed": True, "rationale": "ok"},
        ],
    )
    no_fail_pt = api.get(f"/api/workspaces/{manual}/points/{no_fail_pid}").json()
    e = err(_act(api, manual, no_fail_pt, "verify", revise=True), 409, "point.revise_refused")
    assert e["details"]["reason"] == "no_failed_review"


def _agent_point_with_outcome(
    ow: Any,
    outcome: str,
    *,
    reviews: list[dict[str, Any]] | None = None,
    refuted: bool = False,
    archive_below_bar: bool = False,
) -> str:
    pid = ow.points.create_candidate(
        title=f"Agent {outcome}", problem="p", hypothesis="Old hyp", method="Old method", scores=GOOD
    ).id
    ow.points.transition(pid, "enqueue")
    ow.points.transition(pid, "start_verify")
    ow.points.finish_verification(
        pid,
        outcome,
        evidence_type="reasoning",
        refuted_by={"key": "doi:10.1/prior", "title": "Prior", "verified": True} if refuted else None,
        reasoning_reviews=(
            reviews
            if reviews is not None
            else [
                {"model": "a:1", "family": "a", "passed": False, "rationale": "flaw 1"},
                {"model": "b:1", "family": "b", "passed": False, "rationale": "flaw 2"},
            ]
        ),
        upgrade_experiment="3-seed ablation" if outcome == "verified" else None,
        archive_below_bar=archive_below_bar,
    )
    return pid


def test_fixes_detail_list_and_revise(api: Any, manual: str, ow: Any, err: Any) -> None:
    base = f"/api/workspaces/{manual}/points"
    reviews = [{"model": f"{f}:1", "family": f, "passed": True} for f in ("a", "b")]
    pid = _agent_point_with_outcome(ow, "verified", reviews=reviews)
    url = f"{base}/{pid}"

    def fields(count: int | None, earlier: bool) -> dict[str, Any]:
        point = api.get(url).json()
        row = next(r for r in api.get(base).json()["items"] if r["id"] == pid)
        for data in (point, row):
            assert data["open_fixes"] == count and data["earlier_review_rule"] is earlier
        return point

    old = fields(None, True)
    assert old["reasoning_check"] is None and old["reasoning_reviews"][0]["passed"]
    item = f"{url}/fixes/D1"
    e = err(api.post(item, {"done": True}), 409, "point.fix_refused")
    assert e["details"]["reason"] == "no_check"
    defect = dict(id="D1", severity="fixable", kind="control", statement="Add a control", raised_by=["a"], state="todo")
    check = {"rule": "defects-1", "outcome": "passed", "defects": [defect],
             "card_digest": card_digest(ow.points.get(pid))}
    ow.points.update_fields(pid, {"reasoning_check": check})
    before = fields(1, False)
    assert before["can_revise"] is True
    revision = before["revision"]
    err(api.post(item, {}), 422, "validation_failed")
    err(api.post(item, {"done": "false"}), 422, "validation_failed")
    ow.workspace.read_only = True
    try:
        assert api.post(item, {"done": True}).status_code == 423
    finally:
        ow.workspace.read_only = False
    assert fields(1, False) == before

    after = api.post(item, {"done": True, "revision": revision}).json()
    assert after == fields(0, False)
    assert after["revision"] == revision + 1 and after["can_revise"] is False
    assert after["reasoning_check"]["defects"][0]["done"] is True
    for key in ("status", "history", "scores", "composite", "conclusion", "reasoning_reviews", "flags"):
        assert after[key] == before[key]
    assert after["reasoning_check"]["outcome"] == "passed"
    err(api.post(item, {"done": False, "revision": revision}), 409, "conflict")
    err(_act(api, manual, after, "verify", revise=True), 409, "point.revise_refused")
    assert fields(0, False) == after

    reopened = api.post(item, {"done": False}).json()
    assert reopened == fields(1, False)
    assert reopened["reasoning_check"] == before["reasoning_check"] and reopened["can_revise"]
    assert _act(api, manual, reopened, "verify", revise=True).json()["status"] == "queued"


@pytest.mark.parametrize("disposition", ["fatal", "undecided"])
def test_only_todo_defects_can_be_marked(api: Any, manual: str, ow: Any, err: Any, disposition: str) -> None:
    fatal = disposition == "fatal"
    pid = _agent_point_with_outcome(ow, "rejected" if fatal else "inconclusive")
    defect = dict(id="D1", severity="fatal", kind="already_done", statement="Prior work", raised_by=["a"], state=disposition)
    check = {"rule": "defects-1", "outcome": "failed" if fatal else "undecided", "defects": [defect]}
    ow.points.update_fields(pid, {"reasoning_check": check})
    url = f"/api/workspaces/{manual}/points/{pid}"
    before = api.get(url).json()
    for item, reason in (("D1", "not_a_fix"), ("D2", "no_such_item")):
        error = err(api.post(f"{url}/fixes/{item}", {"done": True}), 409, "point.fix_refused")
        assert error["details"]["reason"] == reason
    assert api.get(url).json() == before


def test_point_detail_can_revise_eligibility(api: Any, manual: str, ow: Any) -> None:
    from orange_core.jobs import JobInfo, JobKind, JobState

    # Eligible statuses: rejected, inconclusive, below_bar (agent origin, failed reasoning reviews, gates pass)
    for outcome in ("rejected", "inconclusive", "below_bar"):
        pid = _agent_point_with_outcome(ow, outcome)
        detail = api.get(f"/api/workspaces/{manual}/points/{pid}").json()
        assert detail["status"] == outcome
        assert detail["can_revise"] is True

    # Ineligible: user point, hard gate failed, no failed review, verified, queued, verifying
    user_pid = ow.points.add_user_point("User idea", actor=Actor.user()).id
    assert api.get(f"/api/workspaces/{manual}/points/{user_pid}").json()["can_revise"] is False

    refuted_pid = _agent_point_with_outcome(ow, "rejected", refuted=True)
    assert api.get(f"/api/workspaces/{manual}/points/{refuted_pid}").json()["can_revise"] is False

    no_fail_pid = _agent_point_with_outcome(
        ow, "rejected", reviews=[{"model": "a:1", "family": "a", "passed": True, "rationale": "ok"}]
    )
    assert api.get(f"/api/workspaces/{manual}/points/{no_fail_pid}").json()["can_revise"] is False

    verified_pid = _agent_point_with_outcome(ow, "verified")
    assert api.get(f"/api/workspaces/{manual}/points/{verified_pid}").json()["can_revise"] is False

    # Paused / needs_input hide revise, just like verify
    paused_pid = _agent_point_with_outcome(ow, "rejected")
    ow.points.pause(paused_pid, "later")
    assert api.get(f"/api/workspaces/{manual}/points/{paused_pid}").json()["can_revise"] is False
    ow.points.resume(paused_pid)
    assert api.get(f"/api/workspaces/{manual}/points/{paused_pid}").json()["can_revise"] is True

    # Active verify job targeting the point hides can_revise; an active explore job or finished verify job does not
    target_pid = _agent_point_with_outcome(ow, "rejected")
    assert api.get(f"/api/workspaces/{manual}/points/{target_pid}").json()["can_revise"] is True
    ow.jobs.jobs.append(
        JobInfo(
            id="J0001",
            kind=JobKind.EXPLORE,
            workspace_id=manual,
            state=JobState.RUNNING,
            params={},
        )
    )
    assert api.get(f"/api/workspaces/{manual}/points/{target_pid}").json()["can_revise"] is True
    active_verify = JobInfo(
        id="J0002",
        kind=JobKind.VERIFY,
        workspace_id=manual,
        state=JobState.RUNNING,
        params={"point_ids": [target_pid], "revise": True},
    )
    ow.jobs.jobs.append(active_verify)
    assert api.get(f"/api/workspaces/{manual}/points/{target_pid}").json()["can_revise"] is False
    active_verify.state = JobState.COMPLETED
    assert api.get(f"/api/workspaces/{manual}/points/{target_pid}").json()["can_revise"] is True

    # Queued / verifying statuses are never revisable on demand
    queued = _act(api, manual, api.get(f"/api/workspaces/{manual}/points/{target_pid}").json(), "verify", revise=True)
    assert queued.status_code == 200 and queued.json()["can_revise"] is False
    ow.points.transition(target_pid, "start_verify")
    assert api.get(f"/api/workspaces/{manual}/points/{target_pid}").json()["can_revise"] is False

