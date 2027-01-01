"""Version history and rollback of the automatic git snapshots (``orange_core.history``, plan §8 Q17)."""

from __future__ import annotations

import shutil

import pytest
from orange_core.events import Actor
from orange_core.explore.jobs import JobService
from orange_core.history import (
    SnapshotNotFound,
    SnapshotsNoRepo,
    list_snapshots,
    parse_reasons,
    preview_rollback,
    rollback,
)
from orange_core.points import PointService
from orange_core.snapshots import snapshot
from orange_core.workspace import WorkspaceJobsActive, init_workspace, open_workspace

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

USER = Actor.user("cli")


@pytest.fixture
def git_ws(tmp_path, orange_home):
    ws = init_workspace(tmp_path / "ws", name="History", git=True, strict_reducers=True)
    try:
        yield ws
    finally:
        ws.close()


def _add(ws, text):
    return PointService(ws).add_user_point(text, actor=USER).id


def test_parse_reasons():
    assert parse_reasons("Orange snapshot: job J0003 completed, P0007 changed") == [
        {"kind": "job", "subject": "J0003", "value": "completed"},
        {"kind": "point", "subject": "P0007"},
    ]
    assert parse_reasons("Orange snapshot: research direction set, run R0001 marked for_paper (+2 more)") == [
        {"kind": "direction"},
        {"kind": "run_marked", "subject": "R0001", "value": "for_paper"},
        {"kind": "more", "value": "2"},
    ]
    assert parse_reasons("Orange snapshot: 3 changes") == [{"kind": "changes", "value": "3"}]
    assert parse_reasons("Orange snapshot: rolled back to abc1234 (2026-12-01)") == [
        {"kind": "rolled_back", "subject": "abc1234", "value": "2026-12-01"}
    ]
    assert parse_reasons("Orange snapshot: imported from my, project.orange.zip") == [
        {"kind": "imported", "subject": "my, project.orange.zip"}
    ]
    assert parse_reasons("Orange snapshot: 3 references imported, 1 references verified") == [
        {"kind": "references_imported", "value": "3"},
        {"kind": "references_verified", "value": "1"},
    ]
    assert parse_reasons(
        "Orange snapshot: reference smith2024 added, reference jones2023 confirmed, "
        "reference lee2022 removed, reference retraction status changed, dataset D0001 created"
    ) == [
        {"kind": "reference", "subject": "smith2024", "value": "added"},
        {"kind": "reference", "subject": "jones2023", "value": "confirmed"},
        {"kind": "reference", "subject": "lee2022", "value": "removed"},
        {"kind": "reference_retractions"},
        {"kind": "dataset", "subject": "D0001", "value": "created"},
    ]
    assert parse_reasons(
        "Orange snapshot: venue profile venue/mine created, venue profile venue/mine deleted, venue targets changed"
    ) == [
        {"kind": "venue_profile", "subject": "venue/mine", "value": "created"},
        {"kind": "venue_profile", "subject": "venue/mine", "value": "deleted"},
        {"kind": "venue_targets"},
    ]
    assert parse_reasons("Fix a typo") == []


def test_history_and_rollback_round_trip(git_ws):
    ws = git_ws
    root = ws.root
    p1 = _add(ws, "First idea about retrieval")
    (root / "direction" / "direction.md").write_text("Version one\n", encoding="utf-8")
    assert snapshot(root, "Orange snapshot: P0001 changed") == "committed"
    status, items, more = list_snapshots(root)
    assert status == "ok" and not more and len(items) == 1
    first = items[0]
    assert first.by_orange and first.reasons == [{"kind": "point", "subject": "P0001"}]

    p2 = _add(ws, "Second idea about distillation")
    (root / "direction" / "direction.md").write_text("Version two\n", encoding="utf-8")
    snapshot(root, "Orange snapshot: P0002 changed")
    (root / "notes.txt").write_text("not yet in any snapshot\n", encoding="utf-8")
    last_seq = ws.state.last_seq

    preview = preview_rollback(ws, first.short)
    assert preview["can_rollback"] and preview["to_seq"] < last_seq
    changed = {item["path"]: item["status"] for item in preview["changed_files"]}
    assert changed["direction/direction.md"] == "revert"
    assert changed["notes.txt"] == "remove"
    assert not any(path.startswith(".orange/events") for path in changed)

    result = rollback(ws, first.short, actor=USER)
    assert set(ws.state.points.points) == {p1}
    assert (root / "direction" / "direction.md").read_text(encoding="utf-8") == "Version one\n"
    assert not (root / "notes.txt").exists()
    # the log is append-only: nothing was removed from it
    assert ws.events.last_seq > last_seq
    assert ws.state.workspace.last_rollback["to_commit"] == first.commit

    status, items, _ = list_snapshots(root)
    subjects = [i.subject for i in items]
    assert subjects[0].startswith("Orange snapshot: rolled back to")
    assert subjects[1].startswith("Orange snapshot: before rollback to")

    # undo: roll back to the version saved before the rollback
    rollback(ws, result["before_commit"], actor=USER)
    assert set(ws.state.points.points) == {p1, p2}
    assert (root / "notes.txt").read_text(encoding="utf-8") == "not yet in any snapshot\n"
    assert (root / "direction" / "direction.md").read_text(encoding="utf-8") == "Version two\n"
    reopened = open_workspace(root, register=False)
    try:
        assert set(reopened.state.points.points) == {p1, p2}
    finally:
        reopened.close()


def test_rollback_refuses_active_jobs_and_marks_jobs_of_the_old_version(git_ws):
    ws = git_ws
    jobs = JobService(ws)
    job = jobs.create("verify", {}, actor=USER)
    jobs.set_state(job.id, "running", actor=Actor.system("test"))
    assert snapshot(ws.root, "Orange snapshot: job started") == "committed"
    target = list_snapshots(ws.root)[1][0].commit
    with pytest.raises(WorkspaceJobsActive) as info:
        rollback(ws, target, actor=USER)
    assert info.value.details["jobs"] == [job.id]
    assert "workspace.jobs_active" in preview_rollback(ws, target)["blockers"]
    jobs.set_state(job.id, "completed", actor=Actor.system("test"))
    snapshot(ws.root, f"Orange snapshot: job {job.id} completed")
    result = rollback(ws, target, actor=USER)
    # at that version the job was running: it cannot continue, it needs a restart
    assert result["jobs_marked"] == [job.id]
    view = jobs.get(job.id)
    assert view.state == "failed" and view.reason == "jobs.needs_restart"


def test_unknown_version_and_no_repo(git_ws, tmp_path):
    _add(git_ws, "An idea")
    snapshot(git_ws.root, "Orange snapshot: P0001 changed")
    with pytest.raises(SnapshotNotFound):
        rollback(git_ws, "deadbeef", actor=USER)
    with pytest.raises(SnapshotNotFound):
        rollback(git_ws, "HEAD; rm -rf /", actor=USER)
    plain = init_workspace(tmp_path / "plain", git=False)
    try:
        assert list_snapshots(plain.root) == ("no_repo", [], False)
        with pytest.raises(SnapshotsNoRepo):
            rollback(plain, "abcd", actor=USER)
    finally:
        plain.close()


def test_a_queued_snapshot_waits_until_the_rollback_is_complete(git_ws, monkeypatch):
    """A background snapshot that was already waiting must not commit the restored files together with the
    event log of before the rollback."""
    import subprocess
    import threading

    from orange_core import history as history_mod

    ws = git_ws
    root = ws.root
    _add(ws, "First idea about retrieval")
    snapshot(root, "Orange snapshot: P0001 changed")
    target = list_snapshots(root)[1][0].commit
    _add(ws, "Second idea about distillation")
    (root / "direction" / "direction.md").write_text("Version two\n", encoding="utf-8")

    original = history_mod._restore
    queued: list[threading.Thread] = []
    blocked: list[bool] = []

    def restore(path, commit):
        if not queued:  # the first restore: a job ends and the server queues a snapshot meanwhile
            thread = threading.Thread(target=snapshot, args=(root, "Orange snapshot: job J0099 completed"))
            queued.append(thread)
            thread.start()
            thread.join(timeout=0.3)
            blocked.append(thread.is_alive())
        original(path, commit)
        queued[0].join(timeout=0.3)
        blocked.append(queued[0].is_alive())

    monkeypatch.setattr(history_mod, "_restore", restore)
    result = rollback(ws, target, actor=USER)
    queued[0].join(timeout=30)
    assert blocked == [True, True]
    newer = subprocess.run(
        ["git", "rev-list", f"{result['before_commit']}..HEAD"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert newer
    for commit in newer:
        found = subprocess.run(
            ["git", "grep", "-q", "workspace.rolled_back", commit, "--", ".orange/events"], cwd=root
        )
        assert found.returncode == 0, commit


def test_import_snapshot_and_rollback_restores_library(git_ws):
    from orange_core.literature import Library
    from orange_core.references.service import ReferenceService
    from orange_core.snapshots import snapshot_reason

    ws = git_ws
    _add(ws, "Initial point before import")
    assert snapshot(ws.root, "Orange snapshot: P0001 changed") == "committed"
    before = list_snapshots(ws.root)[1][0]

    ris = b"TY  - JOUR\nTI  - Constructed sample rollback\nAU  - Ada Example\nPY  - 2024\nER  -\n"
    svc = ReferenceService(ws)
    imp = svc.import_entries(ris, sha256=svc.import_preview(ris)["sha256"], entries=None, actor=USER)
    assert imp["added"] == 1
    ev = ws.events.read_all()[-1]
    msg = snapshot_reason([ev])
    assert msg == "Orange snapshot: 1 references imported"
    assert snapshot(ws.root, msg) == "committed"

    _, items, _ = list_snapshots(ws.root)
    assert items[0].reasons == [{"kind": "references_imported", "value": "1"}]
    assert len(Library.for_workspace(ws).list()) == 1

    rollback(ws, before.short, actor=USER)
    assert Library.for_workspace(ws).list() == []


def test_venue_profile_and_targets_snapshots(git_ws):
    from datetime import date

    from orange_core.events import NewEvent
    from orange_core.i18n import t
    from orange_core.snapshots import snapshot_reason
    from orange_core.venues.events import record_profile_change, set_targets
    from orange_core.venues.loader import VenueRegistry
    from orange_core.venues.own import delete_profile, save_profile

    ws = git_ws
    reg = VenueRegistry.for_workspace(ws)
    profile = {
        "id": "venue/mine",
        "kind": "venue",
        "name": "My Journal",
        "venue_type": "journal",
        "scope": {"summary": "My scope."},
    }
    saved = save_profile(reg, "workspace", profile, expected_revision=None, today=date(2026, 12, 29))
    ev = record_profile_change(ws, "venue/mine", layer="workspace", action=saved.action, file=saved.file, actor=USER)
    reason = snapshot_reason([ev])
    assert reason == "Orange snapshot: venue profile venue/mine created"
    assert snapshot(ws.root, reason) == "committed"

    # Editing a user-layer profile changes no project file: no snapshot reason and no empty commit
    user_saved = save_profile(reg, "user", {**profile, "id": "venue/global"}, expected_revision=None, today=date(2026, 12, 29))
    user_ev = record_profile_change(
        ws, "venue/global", layer="user", action=user_saved.action, file=user_saved.file, actor=USER
    )
    assert snapshot_reason([user_ev]) is None

    # Changing target venues makes a version (both venue.targets_changed and config.changed)
    tev = set_targets(ws, ["venue/mine"], registry=reg, actor=USER)
    treason = snapshot_reason([tev])
    assert treason == "Orange snapshot: venue targets changed"
    assert snapshot(ws.root, treason) == "committed"
    cev = ws.commit(
        NewEvent(
            type="config.changed",
            actor=USER,
            subject=ws.id,
            data={"changed": ["venues.targets"], "source": "api"},
        )
    )[0]
    assert snapshot_reason([cev]) == "Orange snapshot: venue targets changed"
    other_cev = ws.commit(
        NewEvent(
            type="config.changed",
            actor=USER,
            subject=ws.id,
            data={"changed": ["explore.top_k"], "source": "api"},
        )
    )[0]
    assert snapshot_reason([other_cev]) is None

    # Deleting the workspace profile makes a version
    deleted = delete_profile(reg, "workspace", "venue/mine")
    dev = record_profile_change(ws, "venue/mine", layer="workspace", action="deleted", file=deleted.file, actor=USER)
    dreason = snapshot_reason([dev])
    assert dreason == "Orange snapshot: venue profile venue/mine deleted"
    assert snapshot(ws.root, dreason) == "committed"

    _, items, _ = list_snapshots(ws.root)
    assert [i.reasons for i in items[:3]] == [
        [{"kind": "venue_profile", "subject": "venue/mine", "value": "deleted"}],
        [{"kind": "venue_targets"}],
        [{"kind": "venue_profile", "subject": "venue/mine", "value": "created"}],
    ]
    for lang in ("en", "zh-CN"):
        for action in ("created", "updated", "imported", "deleted"):
            text = t("cli.history.reason.venue_profile", lang, subject="venue/mine", value=action)
            assert "venue/mine" in text and text != "cli.history.reason.venue_profile"
        assert t("cli.history.reason.venue_targets", lang) != "cli.history.reason.venue_targets"


def test_plan_reasons_are_translated():
    from orange_core.events import NewEvent
    from orange_core.i18n import t
    from orange_core.snapshots import snapshot_reason

    def message(*types):
        return snapshot_reason([NewEvent(type=x, actor=USER, subject="P0007", data={}) for x in types])

    assert message("plan.saved") is None
    texts = set()
    for type_, value in (("plan.locked", "locked"), ("plan.matched", "answered"), ("plan.judged", "answered")):
        said = message(type_)
        assert said == f"Orange snapshot: plan P0007 {value}"
        assert parse_reasons(said) == [{"kind": "plan", "subject": "P0007", "value": value}]
        for lang in ("en", "zh-CN"):
            text = t("cli.history.reason.plan", lang, subject="P0007", value=value)
            assert "P0007" in text and "cli." not in text
            texts.add(text)
    assert len(texts) == 4
    # leaving earlier runs out belongs to the lock; a verdict after it does not
    assert message("plan.locked", "plan.matched") == "Orange snapshot: plan P0007 locked"
    assert message("plan.locked", "plan.judged") == "Orange snapshot: plan P0007 locked, plan P0007 answered"
