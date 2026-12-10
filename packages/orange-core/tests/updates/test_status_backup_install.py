"""The cached update check, reminders, the pre-update backup and the release installer check."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
import tarfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
import respx
from orange_core.mirrors import install_record_path
from orange_core.paths import HomePaths
from orange_core.updates import (
    BackupFailed,
    BackupManifest,
    InstallerUnverified,
    Release,
    ReleaseFileUnavailable,
    ReleaseNotInstallable,
    UpdateFeedNotFound,
    UpdateFeedUnavailable,
    UpdateStatus,
    auto_check_due,
    check_for_update,
    due_reminder,
    fetch_verified_installer,
    installer_command,
    is_installer_managed,
    make_backup,
    parse_sha256sums,
    prune_update_backups,
    read_status,
    record_reminder,
)
from orange_core.updates.backup import HOME_ARCHIVE, MANIFEST_NAME, WorkspaceBackup
from orange_core.updates.status import NUDGE_AFTER, NUDGE_REPEAT, REMIND_REPEAT
from orange_core.workspace import init_workspace

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def _feed(path: Path, *tags: str) -> str:
    data = [
        {
            "tag_name": tag,
            "prerelease": "b" in tag,
            "published_at": "2026-11-01T00:00:00Z",
            "html_url": f"https://example.org/{tag}",
            "assets": [{"name": "SHA256SUMS", "browser_download_url": f"{tag}/SHA256SUMS"}],
        }
        for tag in tags
    ]
    path.write_text(json.dumps(data), encoding="utf-8")
    return str(path)


# ---------------------------------------------------------------------------------------------- status


def test_check_caches_the_result(orange_home, tmp_path):
    feed = _feed(tmp_path / "feed.json", "v0.3.0", "v0.4.0b1")
    status = check_for_update("0.1.0", channel="stable", feed=feed, now=NOW)
    assert status.latest is not None and status.latest.version == "0.3.0"
    assert status.update_for("0.1.0", "stable") is not None
    assert status.update_for("0.3.0", "stable") is None
    assert status.update_for("0.1.0", "beta") is None  # the cached result is for another channel
    path = HomePaths(orange_home).update_check
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert read_status() == status


def test_failed_check_keeps_the_last_result(orange_home, tmp_path):
    feed = _feed(tmp_path / "feed.json", "v0.3.0")
    check_for_update("0.1.0", channel="stable", feed=feed, now=NOW)
    later = NOW + timedelta(days=1)
    with pytest.raises(UpdateFeedNotFound):
        check_for_update("0.1.0", channel="stable", feed=str(tmp_path / "gone.json"), now=later)
    status = read_status()
    assert status is not None
    assert status.latest is not None and status.latest.version == "0.3.0"
    assert status.checked_at == NOW and status.error_at == later
    assert status.error is not None and status.error.code == "updates.feed_not_found"
    assert status.last_attempt == later


def test_unreadable_status_is_ignored(orange_home):
    path = HomePaths(orange_home).update_check
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{broken", encoding="utf-8")
    assert read_status() is None


def test_auto_check_due():
    assert auto_check_due(None, now=NOW)
    status = UpdateStatus(checked_at=NOW - timedelta(hours=2))
    assert not auto_check_due(status, now=NOW)
    assert auto_check_due(status, now=NOW + timedelta(hours=23))
    failed = status.model_copy(update={"error_at": NOW})
    assert not auto_check_due(failed, now=NOW + timedelta(hours=23))  # a failed attempt counts too


def _available() -> UpdateStatus:
    release = Release(version="0.3.0", tag="v0.3.0")
    return UpdateStatus(channel="stable", checked_at=NOW, latest=release, current_version="0.1.0")


def test_update_reminder_repeats_at_most_daily(orange_home):
    args = {"current_version": "0.1.0", "channel": "stable", "auto_check": False, "installed_at": None}
    status = _available()
    reminder = due_reminder(status, remind=True, now=NOW, **args)
    assert reminder is not None and reminder.kind == "update" and reminder.version == "0.3.0"
    assert due_reminder(status, remind=False, now=NOW, **args) is None
    seen = status.model_copy(update={"reminded_at": NOW, "reminded_version": "0.3.0"})
    assert due_reminder(seen, remind=True, now=NOW + timedelta(hours=1), **args) is None
    assert due_reminder(seen, remind=True, now=NOW + REMIND_REPEAT, **args) is not None
    newer = seen.model_copy(update={"latest": Release(version="0.3.1", tag="v0.3.1")})
    assert due_reminder(newer, remind=True, now=NOW + timedelta(hours=1), **args).version == "0.3.1"
    # installed in the meantime: nothing to say
    assert due_reminder(status, remind=True, now=NOW, **{**args, "current_version": "0.3.0"}) is None


def test_check_hint_without_automatic_checks():
    args = {"current_version": "0.1.0", "channel": "stable", "remind": True}
    installed = NOW - NUDGE_AFTER - timedelta(days=1)
    reminder = due_reminder(None, auto_check=False, installed_at=installed, now=NOW, **args)
    assert reminder is not None and reminder.kind == "check" and reminder.days == 31
    assert due_reminder(None, auto_check=True, installed_at=installed, now=NOW, **args) is None
    assert due_reminder(None, auto_check=False, installed_at=None, now=NOW, **args) is None  # a checkout
    recent = UpdateStatus(checked_at=NOW - timedelta(days=3))
    assert due_reminder(recent, auto_check=False, installed_at=installed, now=NOW, **args) is None
    old = UpdateStatus(checked_at=installed, nudged_at=NOW - timedelta(days=1))
    assert due_reminder(old, auto_check=False, installed_at=None, now=NOW, **args) is None
    assert due_reminder(old, auto_check=False, installed_at=None, now=NOW + NUDGE_REPEAT, **args) is not None


def test_record_reminder(orange_home):
    reminder = due_reminder(
        _available(),
        current_version="0.1.0",
        channel="stable",
        remind=True,
        auto_check=False,
        installed_at=None,
        now=NOW,
    )
    assert reminder is not None
    record_reminder(reminder, now=NOW)
    status = read_status()
    assert status is not None and status.reminded_at == NOW and status.reminded_version == "0.3.0"


# ---------------------------------------------------------------------------------------------- backup


def test_backup_of_home_and_workspaces(orange_home, tmp_path):
    (orange_home / "config.toml").write_text("[ui]\nlocale = 'en'\n", encoding="utf-8")
    (orange_home / "skills").mkdir()
    (orange_home / "skills" / "mine.md").write_text("skill", encoding="utf-8")
    for excluded in ("runtime/env/bin", "cache", "backups"):
        (orange_home / excluded).mkdir(parents=True, exist_ok=True)
    (orange_home / "runtime" / "env" / "bin" / "python").write_text("big", encoding="utf-8")
    (orange_home / "server.json").write_text("{}", encoding="utf-8")
    (orange_home / "app.lock").write_text("", encoding="utf-8")
    (orange_home / "link").symlink_to(tmp_path)
    ws = init_workspace(tmp_path / "ws", name="Thesis", git=False)
    ws.close()
    gone = init_workspace(tmp_path / "gone", name="Gone", git=False)
    gone.close()
    for path in sorted((tmp_path / "gone").rglob("*"), reverse=True):
        path.unlink() if not path.is_dir() or path.is_symlink() else path.rmdir()
    (tmp_path / "gone").rmdir()

    folder, manifest = make_backup(
        reason="update", orange_version="0.1.0", target_version="0.3.0", channel="stable", now=NOW
    )
    assert folder.parent == HomePaths(orange_home).backups
    assert folder.name == "20261201-120000Z-update-0.1.0-to-0.3.0"
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    with tarfile.open(folder / HOME_ARCHIVE) as tar:
        names = set(tar.getnames())
    assert {"config.toml", "skills", "skills/mine.md", "workspaces.json"} <= names
    assert not any(n.split("/")[0] in {"runtime", "cache", "backups", "server.json", "app.lock"} for n in names)
    assert "link" not in names and manifest.skipped == ["link"]
    statuses = {w.name: w.status for w in manifest.workspaces}
    assert statuses == {"Thesis": "ok", "Gone": "missing"}
    archive = Path(next(w.archive for w in manifest.workspaces if w.status == "ok"))
    assert archive.is_file() and "before-0.3.0" in archive.name
    saved = json.loads((folder / MANIFEST_NAME).read_text(encoding="utf-8"))
    assert saved["target_version"] == "0.3.0" and saved["home_files"] == manifest.home_files

    again, _ = make_backup(
        reason="update", orange_version="0.1.0", target_version="0.3.0", include_workspaces=False, now=NOW
    )
    assert again.name.endswith("-2")  # the same second: a new folder, never overwritten


def test_workspace_backups_leave_the_datasets_out(orange_home, tmp_path):
    """Update and migration backups do not copy registered datasets, interrupted imports, reproduction
    packages or writing packs (often many GB, once per update); the data manifest stays as the record.
    A plain ``orange export`` still contains the datasets (only interrupted imports are left out)."""
    import zipfile

    from orange_core.archive import BACKUP_EXCLUDED_PATTERNS, export_workspace
    from orange_core.archive import MANIFEST_NAME as EXPORT_MANIFEST
    from orange_core.migrations import backup_workspace

    ws = init_workspace(tmp_path / "ws", name="Thesis", git=False)
    ws.close()
    root = tmp_path / "ws"
    files = {
        "data/raw/big/x.bin": b"0" * 1024,
        "data/processed/clean.csv": b"a,b\n",
        "data/.orange-staging-01ABC/partial.bin": b"1",
        "data/MANIFEST.sha256": b"",
        "results/repro/W1-pkg/README.md": b"r",
        "papers/packs/W1.zip": b"p",
        "notes.md": b"n",
    }
    for rel, data in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)

    def members(archive: Path) -> set[str]:
        with zipfile.ZipFile(archive) as zf:
            return {n.split("/", 1)[1] for n in zf.namelist() if "/" in n}

    def manifest(archive: Path) -> dict:
        with zipfile.ZipFile(archive) as zf:
            return json.loads(zf.read(EXPORT_MANIFEST))

    _, made = make_backup(reason="update", orange_version="0.1.0", target_version="0.3.0", now=NOW)
    archives = [Path(backup_workspace(root, reason="migration"))]
    archives += [Path(w.archive) for w in made.workspaces if w.status == "ok"]
    for archive in archives:
        names = members(archive)
        assert {"data/MANIFEST.sha256", "notes.md"} <= names
        assert not any(n.startswith(("data/raw/", "data/processed/", "data/.orange-staging-")) for n in names)
        assert not any(n.startswith(("results/repro/", "papers/packs/")) for n in names)
        assert set(BACKUP_EXCLUDED_PATTERNS) <= set(manifest(archive)["excluded"])

    export = export_workspace(root, tmp_path / "out.orange.zip")
    names = members(export.path)
    assert {"data/raw/big/x.bin", "data/processed/clean.csv", "results/repro/W1-pkg/README.md"} <= names
    assert not any(n.startswith("data/.orange-staging-") for n in names)


def test_backup_fails_when_a_workspace_cannot_be_archived(orange_home, tmp_path, monkeypatch):
    from orange_core import migrations

    ws = init_workspace(tmp_path / "ws", name="Thesis", git=False)
    ws.close()

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(migrations, "backup_workspace", broken)
    with pytest.raises(BackupFailed) as info:
        make_backup(reason="update", orange_version="0.1.0", target_version="0.3.0", now=NOW)
    assert info.value.details["step"] == "workspaces"
    manifest = json.loads((Path(info.value.details["path"]) / MANIFEST_NAME).read_text(encoding="utf-8"))
    assert manifest["workspaces"][0]["status"] == "error"


# ---------------------------------------------------------------------------------------------- retention


def _fake_backup(home: Path, name: str, created: datetime, *, reason: str = "update", archives=()) -> Path:
    folder = HomePaths(home).backups / name
    folder.mkdir(parents=True)
    manifest = BackupManifest(
        created_at=created,
        reason=reason,
        orange_version="0.1.0",
        home=str(home),
        workspaces=[
            WorkspaceBackup(id=f"w{i}", path=str(a.parent), status="ok", archive=str(a))
            for i, a in enumerate(archives)
        ],
    )
    (folder / MANIFEST_NAME).write_text(manifest.model_dump_json(), encoding="utf-8")
    return folder


def _archive(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_bytes(b"zip")
    return path


def test_prune_keeps_the_newest_update_backups(orange_home, tmp_path):
    ws_backups = tmp_path / "ws" / ".orange-cache" / "backups"
    archives = [_archive(ws_backups, f"ws-{i}.orange.zip") for i in range(4)]
    # b0 is the oldest, b3 the newest; the names do not sort like the times
    folders = [
        _fake_backup(orange_home, f"b{3 - i}", NOW - timedelta(days=10 - i), archives=[archives[i]])
        for i in range(4)
    ]
    manual_archive = _archive(ws_backups, "manual.orange.zip")
    manual = _fake_backup(orange_home, "manual", NOW - timedelta(days=30), reason="manual", archives=[manual_archive])
    backups = HomePaths(orange_home).backups
    broken = backups / "broken"
    broken.mkdir()
    (broken / MANIFEST_NAME).write_text("{oops", encoding="utf-8")
    bare = backups / "no-manifest"
    bare.mkdir()
    note = backups / "notes.txt"
    note.write_text("mine", encoding="utf-8")

    assert prune_update_backups(0) == []  # 0 keeps all
    assert all(f.exists() for f in folders)
    removed = prune_update_backups(2)
    assert sorted(removed) == sorted(folders[:2])
    assert [f.exists() for f in folders] == [False, False, True, True]
    assert [a.exists() for a in archives] == [False, False, True, True]
    assert manual.exists() and manual_archive.exists()  # never removed
    assert broken.exists() and bare.exists() and note.exists()  # not ours to remove
    assert prune_update_backups(2) == []


def test_prune_removes_only_workspace_archives(orange_home, tmp_path):
    """A manifest is a file in the user's home: what it lists is removed only if it is an export archive in a
    backups folder, never through a link."""
    precious = tmp_path / "thesis" / "paper.tex"
    precious.parent.mkdir()
    precious.write_text("text", encoding="utf-8")
    elsewhere = _archive(tmp_path / "elsewhere", "ws.orange.zip")
    real = _archive(tmp_path / "ws" / "backups", "real.orange.zip")
    link = tmp_path / "ws" / "backups" / "link.orange.zip"
    link.symlink_to(real)
    old = _fake_backup(orange_home, "old", NOW - timedelta(days=5), archives=[precious, elsewhere, link])
    _fake_backup(orange_home, "new", NOW)
    assert prune_update_backups(1) == [old]
    assert not old.exists()
    assert precious.exists() and elsewhere.exists() and link.is_symlink() and real.exists()


def test_prune_never_removes_the_backup_just_made(orange_home):
    later = _fake_backup(orange_home, "later", NOW)  # dated later, e.g. the clock was changed since
    just_made = _fake_backup(orange_home, "just-made", NOW - timedelta(days=1))
    assert prune_update_backups(1, keep_folder=just_made) == [later]
    assert just_made.exists()


def test_prune_removes_what_make_backup_made(orange_home, tmp_path):
    ws = init_workspace(tmp_path / "ws", name="Thesis", git=False)
    ws.close()
    first, m1 = make_backup(reason="update", orange_version="0.1.0", target_version="0.2.0", now=NOW - timedelta(days=1))
    second, m2 = make_backup(reason="update", orange_version="0.2.0", target_version="0.3.0", now=NOW)
    a1, a2 = Path(m1.workspaces[0].archive), Path(m2.workspaces[0].archive)
    assert a1 != a2 and a1.is_file() and a1.parent.name == "backups"
    assert prune_update_backups(1, keep_folder=second) == [first]
    assert not first.exists() and not a1.exists()
    assert second.exists() and a2.is_file()


# ---------------------------------------------------------------------------------------------- installer


def _release_folder(tmp_path: Path, body: bytes, *, listed: bool = True) -> Release:
    folder = tmp_path / "v0.3.0"
    folder.mkdir()
    (folder / "install.sh").write_bytes(body)
    digest = hashlib.sha256(body).hexdigest()
    lines = [f"{'0' * 64}  orange_core-0.3.0-py3-none-any.whl"]
    if listed:
        lines.append(f"{digest} *install.sh")
    (folder / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return Release(version="0.3.0", tag="v0.3.0", source=str(folder), has_installer=True)


def test_parse_sha256sums():
    digest = "a" * 64
    text = f"{digest}  install.sh\n{'B' * 64} *requirements.txt\nnot a line\nshort install2.sh\n"
    assert parse_sha256sums(text) == {"install.sh": digest, "requirements.txt": "b" * 64}


def test_verified_installer(tmp_path):
    release = _release_folder(tmp_path, b"#!/bin/sh\necho ok\n")
    path = fetch_verified_installer(release, tmp_path / "work")
    assert path.read_bytes() == b"#!/bin/sh\necho ok\n"
    assert stat.S_IMODE(path.stat().st_mode) == 0o700


def test_tampered_installer_is_refused(tmp_path):
    release = _release_folder(tmp_path, b"#!/bin/sh\necho ok\n")
    (Path(release.source) / "install.sh").write_bytes(b"#!/bin/sh\necho evil\n")
    with pytest.raises(InstallerUnverified) as info:
        fetch_verified_installer(release, tmp_path / "work")
    assert info.value.details["reason"] == "mismatch"
    assert not (tmp_path / "work" / "install.sh").exists()


def test_unlisted_installer_is_refused(tmp_path):
    release = _release_folder(tmp_path, b"#!/bin/sh\n", listed=False)
    with pytest.raises(InstallerUnverified) as info:
        fetch_verified_installer(release, tmp_path / "work")
    assert info.value.details["reason"] == "not_listed"


def test_a_release_file_that_cannot_be_read(tmp_path):
    """Not a feed error: the list was read, a file of the release was not (no "set feed_url" hint)."""
    release = _release_folder(tmp_path, b"#!/bin/sh\necho ok\n")
    (Path(release.source) / "install.sh").unlink()
    with pytest.raises(ReleaseFileUnavailable) as info:
        fetch_verified_installer(release, tmp_path / "work")
    assert info.value.code == "updates.release_file_unavailable" and info.value.http_status == 502
    assert info.value.details == {"version": "0.3.0", "file": "install.sh", "source": release.source}
    assert isinstance(info.value.__cause__, UpdateFeedNotFound)
    (Path(release.source) / "SHA256SUMS").unlink()
    with pytest.raises(ReleaseFileUnavailable) as info:
        fetch_verified_installer(release, tmp_path / "work")
    assert info.value.details["file"] == "SHA256SUMS"
    assert not (tmp_path / "work" / "install.sh").exists()


@respx.mock
def test_release_files_over_https_that_cannot_be_downloaded(tmp_path):
    body = b"#!/bin/sh\n"
    sums = f"{hashlib.sha256(body).hexdigest()}  install.sh\n"
    gone = "https://files.example/gone"
    respx.get(f"{gone}/SHA256SUMS").mock(return_value=httpx.Response(200, text=sums))
    respx.get(f"{gone}/install.sh").mock(return_value=httpx.Response(404))
    with pytest.raises(ReleaseFileUnavailable) as info:
        fetch_verified_installer(Release(version="0.3.0", tag="v0.3.0", source=gone, has_installer=True), tmp_path)
    assert info.value.details == {"version": "0.3.0", "file": "install.sh", "source": gone, "status": 404}
    down = "https://files.example/down"
    respx.get(f"{down}/SHA256SUMS").mock(side_effect=httpx.ConnectError("offline"))
    with pytest.raises(ReleaseFileUnavailable) as info:
        fetch_verified_installer(Release(version="0.3.0", tag="v0.3.0", source=down, has_installer=True), tmp_path)
    assert info.value.details == {"version": "0.3.0", "file": "SHA256SUMS", "source": down, "error": "ConnectError"}
    assert isinstance(info.value.__cause__, UpdateFeedUnavailable)


def test_release_without_files_is_not_installable(tmp_path):
    with pytest.raises(ReleaseNotInstallable):
        fetch_verified_installer(Release(version="0.3.0", tag="v0.3.0"), tmp_path)


def test_installer_command():
    command = installer_command(
        "/tmp/x/install.sh", version="0.3.0", source="https://e.org/d", mirror_args=["--mirror", "cn"], lang="zh-CN"
    )
    assert command == [
        "sh",
        "/tmp/x/install.sh",
        "--force",
        "--version",
        "0.3.0",
        "--source",
        "https://e.org/d",
        "--mirror",
        "cn",
        "--lang",
        "zh",
    ]


def test_is_installer_managed(orange_home):
    env = HomePaths(orange_home).runtime_env
    env.mkdir(parents=True)
    assert not is_installer_managed(prefix=env)  # no installer record
    install_record_path(orange_home).write_text("schema_version = 1\n", encoding="utf-8")
    assert is_installer_managed(prefix=env)
    assert not is_installer_managed(prefix=sys.prefix)
    link = orange_home / "env-link"
    os.symlink(env, link)
    assert is_installer_managed(prefix=link)
