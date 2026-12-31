"""The workspace migration framework (``orange_core.migrations``, plan §5.19)."""

from __future__ import annotations

import json
import shutil
import zipfile
from pathlib import Path

import pytest
from orange_core import config as config_mod
from orange_core import workspace as workspace_mod
from orange_core.archive import export_workspace, import_workspace
from orange_core.cache_location import MARKER_NAME, move_cache, workspace_paths_for
from orange_core.config import read_toml
from orange_core.events import Actor
from orange_core.migrations import (
    MIGRATIONS,
    Migration,
    MigrationEventsModified,
    MigrationFailed,
    MigrationPathMissing,
    migrate_workspace,
    plan_migrations,
)
from orange_core.paths import home_paths
from orange_core.points import PointService
from orange_core.workspace import (
    WorkspaceNeedsMigration,
    init_workspace,
    open_workspace,
    unregister_workspace,
)

USER = Actor.user("cli")


def _note_step(root: Path) -> None:
    (root / "direction").mkdir(exist_ok=True)  # archives keep no empty folders
    (root / "direction" / "format-2.md").write_text("added by the v1 → v2 step\n", encoding="utf-8")
    md = root / "ORANGE.md"
    md.write_text(md.read_text(encoding="utf-8") + "\n<!-- format 2 -->\n", encoding="utf-8")


STEP = Migration(1, "add a format-2 note", _note_step)


@pytest.fixture
def v1_ws(tmp_path, orange_home):
    ws = init_workspace(tmp_path / "ws", name="Old", git=False)
    PointService(ws).add_user_point("An idea from the old format", actor=USER)
    ws.close()
    toml = ws.root / "orange.toml"
    toml.write_text("# my own comment\n" + toml.read_text(encoding="utf-8"), encoding="utf-8")
    return ws.root


@pytest.fixture
def supports_v2(monkeypatch):
    monkeypatch.setattr(config_mod, "SUPPORTED_SCHEMA_VERSION", 2)
    monkeypatch.setattr(workspace_mod, "SUPPORTED_SCHEMA_VERSION", 2)


def _events_bytes(root: Path) -> bytes:
    return b"".join(p.read_bytes() for p in sorted((root / ".orange" / "events").glob("*.jsonl")))


def test_registry_and_plan():
    assert all(m.to_version == m.from_version + 1 for m in MIGRATIONS)
    assert plan_migrations(1, 1) == []
    assert plan_migrations(1, 2, [STEP]) == [STEP]
    with pytest.raises(MigrationPathMissing) as info:
        plan_migrations(1, 3, [STEP])
    assert info.value.details["missing"] == 2


def test_current_workspace_is_left_alone(v1_ws):
    report = migrate_workspace(v1_ws)
    assert report.status == "current" and not report.changed and report.backup is None


def test_older_workspace_is_refused_on_open(v1_ws, supports_v2):
    with pytest.raises(WorkspaceNeedsMigration) as info:
        open_workspace(v1_ws, register=False)
    assert info.value.details["schema_version"] == 1 and info.value.details["supported"] == 2


def test_dry_run_changes_nothing(v1_ws, supports_v2):
    before = {p: p.read_bytes() for p in v1_ws.rglob("*") if p.is_file() and ".orange-cache" not in p.parts}
    report = migrate_workspace(v1_ws, dry_run=True, migrations=[STEP])
    assert report.status == "older" and report.dry_run and not report.changed
    assert report.verified is True and report.backup is None
    [step] = report.steps
    assert step.added == ["direction/format-2.md"]
    assert set(step.changed) == {"ORANGE.md", "orange.toml"}
    after = {p: p.read_bytes() for p in v1_ws.rglob("*") if p.is_file() and ".orange-cache" not in p.parts}
    assert after == before


def test_migration_backs_up_and_records(v1_ws, supports_v2):
    events = _events_bytes(v1_ws)
    report = migrate_workspace(v1_ws, migrations=[STEP])
    assert report.changed and report.verified
    assert report.backup is not None and report.backup.is_file()
    assert report.backup.parent == v1_ws / ".orange-cache" / "backups"
    with zipfile.ZipFile(report.backup) as zf:
        assert "ws/orange.toml" in zf.namelist()
    text = (v1_ws / "orange.toml").read_text(encoding="utf-8")
    assert text.startswith("# my own comment\n")  # edited in place
    assert read_toml(v1_ws / "orange.toml")["schema_version"] == 2
    assert (v1_ws / "direction" / "format-2.md").is_file()
    # the log only grew: the old bytes are a prefix
    assert _events_bytes(v1_ws).startswith(events)
    ws = open_workspace(v1_ws, register=False)
    try:
        assert len(ws.state.points.points) == 1
        [entry] = ws.state.workspace.migrations
        assert entry["from"] == 1 and entry["to"] == 2
        assert ws.state.workspace.schema_version == 2
    finally:
        ws.close()
    assert migrate_workspace(v1_ws, migrations=[STEP]).status == "current"


def test_the_copy_that_is_checked_does_not_take_the_cache_over(v1_ws, supports_v2, tmp_path, monkeypatch):
    """The workspace is off the list, and a folder that used its cache in Orange home is missing."""
    wid = read_toml(v1_ws / "orange.toml")["project"]["workspace_id"]
    move_cache(v1_ws, wid, "home")
    moved = Path(shutil.copytree(v1_ws, tmp_path / "moved")).resolve()
    shutil.rmtree(v1_ws)
    assert workspace_paths_for(moved).cache_relocated
    marker = home_paths().workspace_cache(wid) / MARKER_NAME
    before = json.loads(marker.read_text())
    assert before["workspace_root"] == str(moved) and before["taken_from"][0]["workspace_root"] == str(v1_ws)
    unregister_workspace(wid)
    assert migrate_workspace(moved, dry_run=True, migrations=[STEP]).verified
    assert json.loads(marker.read_text()) == before


def test_a_step_may_not_touch_the_event_log(v1_ws, supports_v2):
    def bad(root: Path) -> None:
        log = sorted((root / ".orange" / "events").glob("*.jsonl"))[0]
        log.write_bytes(log.read_bytes()[:-10])

    events = _events_bytes(v1_ws)
    with pytest.raises(MigrationEventsModified):
        migrate_workspace(v1_ws, migrations=[Migration(1, "bad", bad)])
    assert _events_bytes(v1_ws) == events
    assert read_toml(v1_ws / "orange.toml")["schema_version"] == 1


def test_a_failing_step_leaves_the_workspace_as_it_was(v1_ws, supports_v2):
    def boom(_root: Path) -> None:
        raise RuntimeError("broken step")

    with pytest.raises(MigrationFailed) as info:
        migrate_workspace(v1_ws, migrations=[Migration(1, "boom", boom)])
    assert Path(info.value.details["backup"]).is_file()
    assert read_toml(v1_ws / "orange.toml")["schema_version"] == 1


def test_import_migrates_an_older_archive(v1_ws, supports_v2, tmp_path, monkeypatch):
    archive = tmp_path / "old.orange.zip"
    export_workspace(v1_ws, archive)
    monkeypatch.setattr("orange_core.migrations.MIGRATIONS", (STEP,))
    result = import_workspace(archive, tmp_path / "imported", git=False, new_id=True)
    assert result.migrated_from == 1 and result.schema_version == 2
    assert (result.path / "direction" / "format-2.md").is_file()
    ws = open_workspace(result.path, register=False)
    try:
        assert ws.config.schema_version == 2
    finally:
        ws.close()
