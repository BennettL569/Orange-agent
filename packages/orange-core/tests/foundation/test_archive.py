"""``orange export`` / ``orange import`` archives (``orange_core.archive``, plan §5.19)."""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import zipfile
from pathlib import Path

import pytest
from orange_core import archive as archive_mod
from orange_core.archive import (
    MANIFEST_NAME,
    ArchiveCorrupt,
    ArchiveNewerVersion,
    ArchiveTooLarge,
    ArchiveUnsafeMember,
    ArchiveUnsupportedFormat,
    ImportDestinationExists,
    NotAnExport,
    export_workspace,
    import_workspace,
)
from orange_core.events import Actor
from orange_core.explore.jobs import JobService
from orange_core.points import PointService
from orange_core.snapshots import snapshot
from orange_core.workspace import init_workspace, list_registered_workspaces, open_workspace

USER = Actor.user("cli")
TOML = 'schema_version = 1\n\n[project]\nname = "Evil"\nworkspace_id = "{wid}"\n'
WID = "6f1c1e0e-2f53-4a59-9d55-0d3c1f7a1b2c"


@pytest.fixture
def exported(tmp_path, orange_home):
    """An export of a workspace with a point and a running job; the original folder is gone."""
    ws = init_workspace(tmp_path / "src" / "project", name="Exported", git=False)
    PointService(ws).add_user_point("Idea worth carrying over", actor=USER)
    jobs = JobService(ws)
    job = jobs.create("verify", {}, actor=USER)
    jobs.set_state(job.id, "running", actor=Actor.system("test"))
    ws.close()
    out = tmp_path / "project.orange.zip"
    export_workspace(ws.root, out, manifest={"workspace_id": ws.id, "name": ws.name})
    return out, ws.id, job.id


def _other_machine(monkeypatch, tmp_path):
    home = tmp_path / "other-home"
    home.mkdir()
    monkeypatch.setenv("ORANGE_HOME", str(home))


def _zip(path: Path, entries: dict[str, bytes | None], *, manifest: dict | None = None, modes=None) -> Path:
    modes = modes or {}
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(MANIFEST_NAME, json.dumps(manifest or {"format": 1, "root": "proj"}))
        for name, data in entries.items():
            info = zipfile.ZipInfo(name)
            info.compress_type = zipfile.ZIP_DEFLATED
            if name in modes:
                info.external_attr = modes[name] << 16
            zf.writestr(info, data or b"")
    return path


def _ok_entries() -> dict[str, bytes | None]:
    return {"proj/orange.toml": TOML.format(wid=WID).encode()}


def test_round_trip_keeps_the_id_on_another_machine(exported, tmp_path, monkeypatch):
    archive, wid, job_id = exported
    _other_machine(monkeypatch, tmp_path)
    result = import_workspace(archive, tmp_path / "restored", git=False)
    assert result.workspace_id == wid and result.from_workspace_id is None
    assert result.jobs_marked == [job_id]
    assert result.git_history == "none"

    def log_bytes(root: Path) -> bytes:
        return b"".join(p.read_bytes() for p in sorted((root / ".orange" / "events").glob("*.jsonl")))

    # the log came over byte for byte; the import only appended (jobs marked, workspace.imported)
    original, restored = log_bytes(tmp_path / "src" / "project"), log_bytes(result.path)
    assert restored.startswith(original) and len(restored) > len(original)
    ws = open_workspace(result.path, register=False)
    try:
        assert len(ws.state.points.points) == 1
        job = JobService(ws).get(job_id)
        assert job.state == "failed" and job.reason == "jobs.needs_restart"
        assert ws.state.workspace.imported["archive"] == "project.orange.zip"
    finally:
        ws.close()
    assert [w.id for w in list_registered_workspaces()] == [wid]
    # nothing left next to the destination
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith(".restored")) == []


def test_known_id_gets_a_new_one(exported, tmp_path):
    archive, wid, _ = exported  # the source workspace is registered on this machine
    result = import_workspace(archive, tmp_path / "copy", git=False)
    assert result.workspace_id != wid
    assert result.from_workspace_id == wid and result.id_reason == "registered"
    ws = open_workspace(result.path, register=False)
    try:
        assert ws.id == result.workspace_id
        assert ws.state.workspace.workspace_id == result.workspace_id
    finally:
        ws.close()
    forced = import_workspace(archive, tmp_path / "copy2", git=False, new_id=True)
    assert forced.id_reason == "requested"


def test_destination_must_be_new_or_empty(exported, tmp_path):
    archive, _, _ = exported
    dest = tmp_path / "busy"
    dest.mkdir()
    (dest / "file.txt").write_text("x")
    with pytest.raises(ImportDestinationExists):
        import_workspace(archive, dest, git=False)
    empty = tmp_path / "empty"
    empty.mkdir()
    assert import_workspace(archive, empty, git=False, new_id=True).path == empty.resolve()


def test_git_history_is_dropped_with_no_git(tmp_path, orange_home):
    entries = {**_ok_entries(), "proj/.git/config": b"[core]\n\tfsmonitor = touch /tmp/pwned\n"}
    archive = _zip(tmp_path / "a.orange.zip", entries)
    result = import_workspace(archive, tmp_path / "out", git=False)
    assert result.git_history == "dropped"
    assert not (result.path / ".git").exists()


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_git_history_is_kept_with_a_safe_configuration(tmp_path, orange_home):
    ws = init_workspace(tmp_path / "src" / "project", name="With history", git=True)
    PointService(ws).add_user_point("A point worth a snapshot", actor=USER)
    ws.close()
    assert snapshot(ws.root, "Orange snapshot: P0001 changed") == "committed"
    git_dir = ws.root / ".git"
    pwned = tmp_path / "pwned"
    with (git_dir / "config").open("a", encoding="utf-8") as fh:
        fh.write(
            f'[core]\n\tfsmonitor = "touch {pwned}"\n\tsshCommand = evil\n[include]\n\tpath = /etc/evil\n'
        )
        fh.write('[remote "origin"]\n\turl = https://example.invalid/x.git\n')
    (git_dir / "hooks").mkdir(exist_ok=True)
    (git_dir / "hooks" / "pre-commit").write_text(f"#!/bin/sh\ntouch {pwned}\n")
    (git_dir / "objects" / "info").mkdir(parents=True, exist_ok=True)
    (git_dir / "objects" / "info" / "alternates").write_text("/somewhere/else/objects\n")
    archive = tmp_path / "with-git.orange.zip"
    export_workspace(ws.root, archive, include_git=True, manifest={"workspace_id": ws.id, "name": ws.name})

    result = import_workspace(archive, tmp_path / "restored", new_id=True)
    assert result.git_history == "kept" and result.git == "existing"
    config = (result.path / ".git" / "config").read_text()
    assert "fsmonitor" not in config and "sshCommand" not in config and "include" not in config
    assert "origin" not in config and "repositoryformatversion" in config
    assert list((result.path / ".git" / "hooks").iterdir()) == []
    assert not (result.path / ".git" / "objects" / "info" / "alternates").exists()
    log = subprocess.run(
        ["git", "log", "--format=%s"], cwd=result.path, capture_output=True, text=True, check=True
    ).stdout.splitlines()
    assert log[0] == "Orange snapshot: imported from with-git.orange.zip"
    assert "Orange snapshot: P0001 changed" in log  # the history came along
    assert not pwned.exists()

    dropped = import_workspace(archive, tmp_path / "plain", new_id=True, git=False)
    assert dropped.git_history == "dropped" and not (dropped.path / ".git").exists()


def test_nested_repositories_and_git_files_are_not_restored(tmp_path, orange_home):
    nested = _zip(tmp_path / "n.orange.zip", {**_ok_entries(), "proj/data/lib/.git/config": b"[core]\n"})
    with pytest.raises(ArchiveUnsafeMember) as info:
        import_workspace(nested, tmp_path / "o1", git=False)
    assert info.value.details["reason"] == "nested_repository"
    gitfile = _zip(tmp_path / "g.orange.zip", {**_ok_entries(), "proj/.git": b"gitdir: /etc/elsewhere\n"})
    result = import_workspace(gitfile, tmp_path / "o2", git=True)
    assert result.git_history == "dropped"
    assert not (result.path / ".git").is_file()


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("proj/../evil.txt", "parent"),
        ("/etc/evil", "absolute"),
        ("C:/evil", "drive"),
        ("proj\\..\\evil", "backslash"),
        ("other/evil.txt", "outside_root"),
        ("proj//evil.txt", "bad_name"),
    ],
)
def test_unsafe_names_are_refused(tmp_path, orange_home, name, reason):
    archive = _zip(tmp_path / "a.orange.zip", {**_ok_entries(), name: b"x"})
    with pytest.raises(ArchiveUnsafeMember) as info:
        import_workspace(archive, tmp_path / "out", git=False)
    assert info.value.details["reason"] == reason
    assert not (tmp_path / "out").exists()
    assert not any(p.name.startswith(".out.importing") for p in tmp_path.iterdir())


def test_links_duplicates_and_case_conflicts_are_refused(tmp_path, orange_home):
    link = _zip(
        tmp_path / "l.orange.zip",
        {**_ok_entries(), "proj/link": b"/etc/passwd"},
        modes={"proj/link": stat.S_IFLNK | 0o777},
    )
    with pytest.raises(ArchiveUnsafeMember) as info:
        import_workspace(link, tmp_path / "o1", git=False)
    assert info.value.details["reason"] == "link"

    case = _zip(tmp_path / "c.orange.zip", {**_ok_entries(), "proj/Notes.md": b"a", "proj/notes.md": b"b"})
    with pytest.raises(ArchiveUnsafeMember) as info:
        import_workspace(case, tmp_path / "o2", git=False)
    assert info.value.details["reason"] == "case_conflict"

    dup = tmp_path / "d.orange.zip"
    with zipfile.ZipFile(dup, "w") as zf:
        zf.writestr(MANIFEST_NAME, json.dumps({"format": 1, "root": "proj"}))
        zf.writestr("proj/orange.toml", TOML.format(wid=WID))
        with pytest.warns(UserWarning):
            zf.writestr("proj/orange.toml", TOML.format(wid=WID))
    with pytest.raises(ArchiveUnsafeMember) as info:
        import_workspace(dup, tmp_path / "o3", git=False)
    assert info.value.details["reason"] == "duplicate"


def test_size_limits(tmp_path, orange_home, monkeypatch):
    big = _zip(tmp_path / "b.orange.zip", {**_ok_entries(), "proj/zeros.bin": b"\0" * (3 * 1024 * 1024)})
    monkeypatch.setattr(archive_mod, "MAX_COMPRESSION_RATIO", 100)
    with pytest.raises(ArchiveTooLarge) as info:
        import_workspace(big, tmp_path / "o1", git=False)
    assert info.value.details["kind"] == "ratio"
    noisy = _zip(tmp_path / "n.orange.zip", {**_ok_entries(), "proj/noise.bin": os.urandom(4096)})
    with pytest.raises(ArchiveTooLarge) as info:
        import_workspace(noisy, tmp_path / "o2", git=False, max_bytes=1024)
    assert info.value.details["kind"] == "size"
    monkeypatch.setattr(archive_mod, "MAX_MEMBERS", 1)
    with pytest.raises(ArchiveTooLarge) as info:
        import_workspace(big, tmp_path / "o3", git=False)
    assert info.value.details["kind"] == "members"


def test_lying_sizes_are_a_corrupt_archive(tmp_path, orange_home):
    archive = _zip(tmp_path / "x.orange.zip", {**_ok_entries(), "proj/data.txt": b"A" * 5000})
    raw = bytearray(archive.read_bytes())
    with zipfile.ZipFile(archive) as zf:
        info = zf.getinfo("proj/data.txt")
    # shrink the declared size in the central directory: the member yields more than it declares
    central = raw.rfind(b"PK\x01\x02", 0, raw.rfind(b"proj/data.txt") + 1)
    raw[central + 24 : central + 28] = (100).to_bytes(4, "little")
    archive.write_bytes(bytes(raw))
    assert info.file_size == 5000
    with pytest.raises(ArchiveCorrupt):
        import_workspace(archive, tmp_path / "out", git=False)
    assert not (tmp_path / "out").exists()


def test_not_an_export_and_newer_versions(tmp_path, orange_home):
    plain = tmp_path / "plain.zip"
    with zipfile.ZipFile(plain, "w") as zf:
        zf.writestr("proj/orange.toml", TOML.format(wid=WID))
    with pytest.raises(NotAnExport):
        import_workspace(plain, tmp_path / "o1", git=False)
    garbage = tmp_path / "garbage.orange.zip"
    garbage.write_bytes(b"not a zip at all")
    with pytest.raises(ArchiveCorrupt):
        import_workspace(garbage, tmp_path / "o2", git=False)
    newer_format = _zip(tmp_path / "f.orange.zip", _ok_entries(), manifest={"format": 99, "root": "proj"})
    with pytest.raises(ArchiveUnsupportedFormat):
        import_workspace(newer_format, tmp_path / "o3", git=False)
    newer_schema = _zip(
        tmp_path / "s.orange.zip",
        {
            "proj/orange.toml": TOML.format(wid=WID)
            .replace("schema_version = 1", "schema_version = 99")
            .encode()
        },
    )
    with pytest.raises(ArchiveNewerVersion):
        import_workspace(newer_schema, tmp_path / "o4", git=False)
    no_toml = _zip(tmp_path / "n.orange.zip", {"proj/README.md": b"hi"})
    with pytest.raises(NotAnExport):
        import_workspace(no_toml, tmp_path / "o5", git=False)
    bad_root = _zip(tmp_path / "r.orange.zip", _ok_entries(), manifest={"format": 1, "root": "../x"})
    with pytest.raises(NotAnExport):
        import_workspace(bad_root, tmp_path / "o6", git=False)
