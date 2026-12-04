"""Every release's frozen sample workspace opens and migrates with the current code (plan §5.19).

The samples live in ``tests/fixtures/workspaces/<release>/`` (made with ``scripts/make_sample_workspace.py`` and
that release's CLI; see ``docs/dev/WORKSPACE.md``). For each one the test copies the workspace, migrates it
to the current format the way ``orange migrate`` does (backup, steps on a copy, verification), opens it with
strict reducers and compares the projection with what the release itself projected (``expected.json``). It
also imports the sample from an export archive. A new migration step therefore cannot ship without working
on the real files of every earlier release.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from orange_core import config as config_mod
from orange_core import workspace as workspace_mod
from orange_core.archive import export_workspace, import_workspace
from orange_core.config import read_toml
from orange_core.migrations import Migration, migrate_workspace
from orange_core.workspace import open_workspace

SAMPLES = Path(__file__).resolve().parents[1] / "fixtures" / "workspaces"
RELEASES = sorted(p.name for p in SAMPLES.iterdir() if (p / "workspace" / "orange.toml").is_file())


def _value(x: object) -> str:
    return str(getattr(x, "value", x))


def _expected(release: str) -> dict:
    return json.loads((SAMPLES / release / "expected.json").read_text(encoding="utf-8"))


def _copy(release: str, dest: Path) -> Path:
    shutil.copytree(SAMPLES / release / "workspace", dest)
    return dest


def _check_state(root: Path, expected: dict) -> None:
    ws = open_workspace(root, register=False)
    try:
        assert ws.read_only is False
        assert ws.id == expected["workspace_id"]
        state = ws.state
        assert not state.errors
        assert state.last_seq >= expected["last_seq"]
        assert {pid: _value(p.status) for pid, p in state.points.points.items()} == expected["points"]
        assert {jid: _value(j.state) for jid, j in state.jobs.jobs.items()} == expected["jobs"]
        assert {qid: _value(q.status) for qid, q in state.questions.questions.items()} == expected[
            "questions"
        ]
    finally:
        ws.close()


def test_the_release_samples_are_there():
    assert "v0.1.0" in RELEASES
    for release in RELEASES:
        expected = _expected(release)
        assert release == f"v{expected['orange_version']}"
        assert (SAMPLES / release / "README.md").is_file()
        assert not (SAMPLES / release / "workspace" / ".orange-cache").exists()


@pytest.mark.parametrize("release", RELEASES)
def test_sample_migrates_and_opens(release, tmp_path, orange_home):
    expected = _expected(release)
    root = _copy(release, tmp_path / "ws")
    events_before = sorted((root / ".orange" / "events").glob("*.jsonl"))
    before = {p.name: p.read_bytes() for p in events_before}
    dry = migrate_workspace(root, dry_run=True)
    assert dry.status in ("current", "older")
    report = migrate_workspace(root)
    assert report.status == dry.status
    if report.status == "older":
        assert report.changed and report.backup is not None and report.verified
    _check_state(root, expected)
    # migrating never rewrites the event log: every old byte is still there
    for name, data in before.items():
        assert (root / ".orange" / "events" / name).read_bytes().startswith(data)


@pytest.mark.parametrize("release", RELEASES)
def test_sample_imports_from_an_archive(release, tmp_path, orange_home):
    expected = _expected(release)
    root = _copy(release, tmp_path / "sample")
    archive = tmp_path / "sample.orange.zip"
    export_workspace(root, archive)
    result = import_workspace(archive, tmp_path / "imported", git=False)
    assert result.workspace_id == expected["workspace_id"]
    _check_state(result.path, expected)


@pytest.mark.parametrize("release", RELEASES)
def test_framework_on_the_sample_with_a_future_step(release, tmp_path, orange_home, monkeypatch):
    """A made-up step to format ``current + 1`` runs on every real sample (backup, copy, verification)."""
    expected = _expected(release)
    root = _copy(release, tmp_path / "ws")
    current = config_mod.SUPPORTED_SCHEMA_VERSION
    version = read_toml(root / "orange.toml").get("schema_version", 1)
    if version != current:
        migrate_workspace(root)

    def touch_every_point(ws_root: Path) -> None:
        for card in sorted(ws_root.glob("points/*/point.md")):
            card.write_text(card.read_text(encoding="utf-8") + "\n", encoding="utf-8")

    monkeypatch.setattr(config_mod, "SUPPORTED_SCHEMA_VERSION", current + 1)
    monkeypatch.setattr(workspace_mod, "SUPPORTED_SCHEMA_VERSION", current + 1)
    step = Migration(current, "append a newline to every point card", touch_every_point)
    report = migrate_workspace(root, migrations=[step])
    assert report.changed and report.verified and report.backup is not None
    assert len(report.steps[0].changed) == len(expected["points"]) + 1  # the cards and orange.toml
    _check_state(root, expected)
