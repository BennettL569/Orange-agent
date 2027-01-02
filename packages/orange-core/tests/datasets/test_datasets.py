"""The dataset registry: import, register, edit, rehash, remove, MANIFEST.sha256 and DATASHEET.md."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
from pathlib import Path

import pytest
from orange_core.datasets import (
    DataImportLimits,
    DataImportSymlinkEscape,
    DataImportTooLarge,
    DataInvalid,
    DataPathInvalid,
    DatasetAlreadyRegistered,
    DatasetNotFound,
    DatasetService,
    manifest_sha256,
    manifest_status,
)
from orange_core.datasets.manifest import hash_cache
from orange_core.errors import ConflictError
from orange_core.events import Actor
from orange_core.experiments import ExperimentService
from orange_core.snapshots import snapshot_reason
from orange_core.workspace import Workspace, open_workspace


@pytest.fixture
def svc(workspace: Workspace) -> DatasetService:
    return DatasetService(workspace)


def make_folder(root: Path) -> Path:
    (root / "train").mkdir(parents=True)
    (root / "train" / "a.csv").write_text("x,y\n1,2\n", encoding="utf-8")
    (root / "train" / "b.csv").write_text("x,y\n3,4\n", encoding="utf-8")
    (root / "README.txt").write_text("toy data\n", encoding="utf-8")
    return root


def manifest_lines(ws: Workspace) -> dict[str, str]:
    text = (ws.paths.data / "MANIFEST.sha256").read_text(encoding="utf-8")
    out = {}
    for line in text.splitlines():
        sha, _, rel = line.partition("  ")
        out[rel] = sha
    return out


def test_import_folder(svc: DatasetService, workspace: Workspace, tmp_path: Path) -> None:
    src = make_folder(tmp_path / "toy-data")
    out = svc.import_dataset(
        src,
        {"name": "Toy data", "license": "CC-BY-4.0", "source": "https://example.org/toy", "version": "1.0"},
        actor=Actor.user("cli"),
    )
    ds = out.dataset
    assert ds.id == "D0001" and ds.slug == "toy-data" and ds.path == "data/raw/toy-data" and ds.kind == "raw"
    assert ds.files == 3 and ds.imported and ds.original_name == "toy-data" and ds.license_known
    target = workspace.root / ds.path
    assert (target / "train" / "a.csv").read_text(encoding="utf-8") == "x,y\n1,2\n"
    # raw files are read-only, folders stay writable
    mode = (target / "train" / "a.csv").stat().st_mode
    assert not mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)
    assert (target / "train").stat().st_mode & stat.S_IWUSR
    # no staging folder left
    assert not [p for p in workspace.paths.data.iterdir() if p.name.startswith(".orange-staging")]
    # the manifest is sha256sum-compatible
    lines = manifest_lines(workspace)
    assert set(lines) == {"raw/toy-data/README.txt", "raw/toy-data/train/a.csv", "raw/toy-data/train/b.csv"}
    for rel, sha in lines.items():
        assert hashlib.sha256((workspace.paths.data / rel).read_bytes()).hexdigest() == sha
    text = (workspace.paths.data / "MANIFEST.sha256").read_text(encoding="utf-8")
    assert text.endswith("\n") and "\r" not in text and list(lines) == sorted(lines)
    # the datasheet is generated
    sheet = (workspace.paths.data / "DATASHEET.md").read_text(encoding="utf-8")
    assert "D0001" in sheet and "Toy data" in sheet and "CC-BY-4.0" in sheet and ds.sha256 in sheet
    assert manifest_sha256(workspace.paths) in sheet
    # registry, events, gitignore
    assert [d.id for d in svc.list()] == ["D0001"]
    events = [e for e in workspace.events.read_all() if e.type.startswith("dataset.")]
    assert [e.type for e in events] == ["dataset.created"] and "/" not in str(events[0].data["original_name"])
    gitignore = workspace.paths.gitignore.read_text(encoding="utf-8").splitlines()
    assert (
        "data/raw/" in gitignore and "data/processed/" in gitignore and "data/.orange-staging-*/" in gitignore
    )
    assert svc.status(ds)["status"] == "ok"


def test_import_single_file_and_slug_collision(
    svc: DatasetService, workspace: Workspace, tmp_path: Path
) -> None:
    f = tmp_path / "measurements.csv"
    f.write_text("t,v\n0,1\n", encoding="utf-8")
    one = svc.import_dataset(f, {"name": "Measurements"}, kind="processed").dataset
    assert one.path == "data/processed/measurements" and one.files == 1 and one.kind == "processed"
    assert (workspace.root / one.path / "measurements.csv").is_file()
    assert not one.license_known
    # processed files keep their write bits
    assert (workspace.root / one.path / "measurements.csv").stat().st_mode & stat.S_IWUSR
    two = svc.import_dataset(f, {"name": "Measurements"}, kind="processed").dataset
    assert two.id == "D0002" and two.path == "data/processed/measurements-2"
    # the same content gives the same fingerprint
    assert one.sha256 == two.sha256


def test_non_ascii_name_gets_a_generic_slug(svc: DatasetService, tmp_path: Path) -> None:
    f = tmp_path / "x.csv"
    f.write_text("1\n", encoding="utf-8")
    ds = svc.import_dataset(f, {"name": "气象数据"}).dataset
    assert ds.slug == "dataset" and ds.name == "气象数据"


def test_link_leaving_the_source_is_refused(
    svc: DatasetService, workspace: Workspace, tmp_path: Path
) -> None:
    src = make_folder(tmp_path / "src")
    secret = tmp_path / "secret.txt"
    secret.write_text("secret", encoding="utf-8")
    os.symlink(secret, src / "leak.txt")
    with pytest.raises(DataImportSymlinkEscape) as err:
        svc.import_dataset(src, {"name": "x"})
    assert err.value.details["path"] == "leak.txt"
    assert svc.list() == []
    assert not (workspace.paths.data_raw / "x").exists()


def test_link_inside_the_source_is_skipped_with_a_warning(svc: DatasetService, tmp_path: Path) -> None:
    src = make_folder(tmp_path / "src")
    os.symlink(src / "README.txt", src / "again.txt")
    (src / ".git").mkdir()
    (src / ".git" / "HEAD").write_text("ref", encoding="utf-8")
    out = svc.import_dataset(src, {"name": "x"})
    assert "symlink_skipped:again.txt" in out.warnings and "dir_skipped:.git" in out.warnings
    assert out.dataset.files == 3


def test_hidden_names_are_neither_imported_nor_counted(
    svc: DatasetService, workspace: Workspace, tmp_path: Path
) -> None:
    """One rule for the import and the fingerprint / manifest: hidden names are not data. A Hugging Face
    or git-cloned folder carries .gitattributes; it must not make the dataset 'changed' right away."""
    src = tmp_path / "hf-dump"
    (src / ".cfg").mkdir(parents=True)
    (src / "a.csv").write_text("x\n1\n", encoding="utf-8")
    (src / ".hidden.cfg").write_text("k=1\n", encoding="utf-8")
    (src / ".gitattributes").write_text("*.csv filter=lfs\n", encoding="utf-8")
    (src / ".cfg" / "b.txt").write_text("b\n", encoding="utf-8")
    out = svc.import_dataset(src, {"name": "HF dump"})
    ds = out.dataset
    assert ds.files == 1
    assert {"hidden_skipped:.cfg", "hidden_skipped:.gitattributes", "hidden_skipped:.hidden.cfg"} <= set(
        out.warnings
    )
    target = workspace.root / ds.path
    assert sorted(p.name for p in target.iterdir()) == ["a.csv"]
    assert svc.status(ds) == {"status": "ok", "files_now": 1, "bytes_now": 4}
    assert set(manifest_lines(workspace)) == {"raw/hf-dump/a.csv"}
    assert not svc.manifest_status()["stale"]
    only_hidden = tmp_path / "only-hidden"
    only_hidden.mkdir()
    (only_hidden / ".env").write_text("x", encoding="utf-8")
    with pytest.raises(DataPathInvalid) as err:
        svc.import_dataset(only_hidden, {"name": "x"})
    assert err.value.details["reason"] == "empty"
    # a folder from a macOS external disk: one AppleDouble file per data file, warnings capped
    apple = tmp_path / "from-exfat"
    apple.mkdir()
    for i in range(60):
        (apple / f"f{i:02d}.csv").write_text(f"{i}\n", encoding="utf-8")
        (apple / f"._f{i:02d}.csv").write_bytes(b"\x00\x05\x16\x07")
    out = svc.import_dataset(apple, {"name": "From exFAT"})
    assert out.dataset.files == 60 and svc.status(out.dataset)["status"] == "ok"
    assert sum(w.startswith("hidden_skipped:") for w in out.warnings) == 50


def test_a_data_folder_linked_to_another_disk(workspace: Workspace, tmp_path: Path) -> None:
    """data/ may be a link (data_root resolves it): statuses, cache keys, registration, rehash, the
    manifest and the reproduction package's copy of it all work through it."""
    elsewhere = tmp_path / "other-disk" / "orange-data"
    elsewhere.parent.mkdir()
    data = workspace.paths.data
    if data.exists():
        shutil.move(str(data), str(elsewhere))
    else:
        elsewhere.mkdir()
    os.symlink(elsewhere, data)
    svc = DatasetService(workspace)
    first = make_folder(tmp_path / "first")
    second = make_folder(tmp_path / "second")
    (second / "README.txt").write_text("another readme\n", encoding="utf-8")
    (second / "train" / "a.csv").write_text("x,y\n7,7\n", encoding="utf-8")
    d1 = svc.import_dataset(first, {"name": "First"}).dataset
    d2 = svc.import_dataset(second, {"name": "Second"}).dataset
    assert (elsewhere / "raw" / "first" / "README.txt").is_file()
    assert [(d["id"], d["status"]) for d in svc.list_with_status()] == [("D0001", "ok"), ("D0002", "ok")]
    keys = set(hash_cache(workspace.paths).entries)
    assert {"raw/first/README.txt", "raw/second/README.txt"} <= keys and "README.txt" not in keys
    # raw/ or processed/ themselves must not be links, even below a linked data/
    linked = tmp_path / "linked-processed"
    (linked / "y").mkdir(parents=True)
    (linked / "y" / "f.csv").write_text("1\n", encoding="utf-8")
    if (elsewhere / "processed").is_dir():
        (elsewhere / "processed").rmdir()  # empty: the workspace made it
    os.symlink(linked, elsewhere / "processed")
    with pytest.raises(DataPathInvalid) as err:
        svc.register("data/processed/y", {"name": "Y"})
    assert err.value.details["reason"] == "link"
    (elsewhere / "processed").unlink()
    (elsewhere / "processed" / "x").mkdir(parents=True)
    (elsewhere / "processed" / "x" / "f.csv").write_text("f\n", encoding="utf-8")
    reg = svc.register("data/processed/x", {"name": "X"}).dataset
    assert svc.status(reg)["status"] == "ok"
    assert svc.rehash(d1.id)[1] is False and svc.rehash(d2.id)[1] is False
    status = svc.manifest_status()
    assert status["exists"] and not status["stale"] and status["files"] == 7
    from orange_core.repro.package import _Builder

    builder = _Builder(workspace, include_code=False, include_plan=False)
    assert builder.data() == 3
    assert "data/MANIFEST.sha256" in builder.files and not builder.excluded


def test_source_inside_the_workspace_is_refused(svc: DatasetService, workspace: Workspace) -> None:
    with pytest.raises(DataPathInvalid) as err:
        svc.import_dataset(workspace.root, {"name": "x"})
    assert err.value.details["reason"] == "contains_workspace"
    inside = workspace.paths.data / "raw" / "mine"
    inside.mkdir(parents=True)
    (inside / "a.txt").write_text("a", encoding="utf-8")
    with pytest.raises(DataPathInvalid) as err:
        svc.import_dataset(inside, {"name": "x"})
    assert err.value.details["reason"] == "inside_workspace_state"
    with pytest.raises(DataPathInvalid) as err:
        svc.import_dataset("relative/path", {"name": "x"})
    assert err.value.details["reason"] == "not_absolute"


def test_limits(svc: DatasetService, workspace: Workspace, tmp_path: Path) -> None:
    src = make_folder(tmp_path / "src")
    with pytest.raises(DataImportTooLarge) as err:
        svc.import_dataset(src, {"name": "x"}, limits=DataImportLimits(max_files=2))
    assert err.value.details["what"] == "files" and err.value.http_status == 413
    with pytest.raises(DataImportTooLarge) as err:
        svc.import_dataset(src, {"name": "x"}, limits=DataImportLimits(max_total_bytes=10))
    assert err.value.details["what"] == "total"
    with pytest.raises(DataImportTooLarge) as err:
        svc.import_dataset(src, {"name": "x"}, limits=DataImportLimits(reserve_bytes=1 << 62))
    assert err.value.details["what"] == "free_space"
    assert svc.list() == []


def test_failure_cleans_the_staging_folder(
    svc: DatasetService, workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = make_folder(tmp_path / "src")
    from orange_core.datasets import service as service_mod

    def boom(*args: object, **kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(service_mod.os, "rename", boom)
    with pytest.raises(Exception) as err:
        svc.import_dataset(src, {"name": "x"})
    assert getattr(err.value, "code", "") == "data.storage_failed"
    assert err.value.details["reason"] == "no_space"  # type: ignore[attr-defined]
    assert [p.name for p in workspace.paths.data.iterdir() if p.name.startswith(".")] == []
    assert svc.list() == []


def test_invalid_metadata(svc: DatasetService, tmp_path: Path) -> None:
    f = tmp_path / "a.csv"
    f.write_text("1", encoding="utf-8")
    with pytest.raises(DataInvalid) as err:
        svc.import_dataset(f, {"name": ""})
    assert err.value.details["field"] == "name"
    with pytest.raises(DataInvalid):
        svc.import_dataset(f, {"name": "x"}, kind="weird")
    with pytest.raises(DataInvalid):
        svc.import_dataset(f, {"name": "x", "colour": "red"})


def test_register_in_place(svc: DatasetService, workspace: Workspace) -> None:
    folder = workspace.paths.data_processed / "features"
    folder.mkdir(parents=True)
    (folder / "f.parquet").write_bytes(b"PAR1")
    out = svc.register("data/processed/features", {"name": "Features", "license": "MIT"})
    ds = out.dataset
    assert ds.id == "D0001" and not ds.imported and ds.path == "data/processed/features" and ds.files == 1
    assert "processed/features/f.parquet" in manifest_lines(workspace)
    with pytest.raises(DatasetAlreadyRegistered) as err:
        svc.register("data/processed/features", {"name": "again"})
    assert err.value.details["dataset"] == "D0001" and err.value.http_status == 409
    with pytest.raises(DataPathInvalid) as err2:
        svc.register("data/elsewhere/x", {"name": "x"})
    assert err2.value.details["reason"] == "not_inside_data"
    with pytest.raises(DataPathInvalid) as err2:
        svc.register("data/raw/../../orange.toml", {"name": "x"})
    assert err2.value.details["reason"] == "not_inside_data"


def test_register_refuses_links(svc: DatasetService, workspace: Workspace, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.txt").write_text("a", encoding="utf-8")
    workspace.paths.data_raw.mkdir(parents=True, exist_ok=True)
    os.symlink(outside, workspace.paths.data_raw / "linked")
    with pytest.raises(DataPathInvalid) as err:
        svc.register("data/raw/linked", {"name": "x"})
    assert err.value.details["reason"] == "link"


def test_raw_register_makes_files_read_only(svc: DatasetService, workspace: Workspace) -> None:
    folder = workspace.paths.data_raw / "survey"
    folder.mkdir(parents=True)
    (folder / "answers.csv").write_text("a\n", encoding="utf-8")
    svc.register("data/raw/survey", {"name": "Survey"})
    assert not (folder / "answers.csv").stat().st_mode & stat.S_IWUSR


def test_update_with_revision(svc: DatasetService, workspace: Workspace, tmp_path: Path) -> None:
    f = tmp_path / "a.csv"
    f.write_text("1", encoding="utf-8")
    ds = svc.import_dataset(f, {"name": "A"}).dataset
    updated = svc.update(ds.id, {"license": "CC0-1.0", "version": "2"}, expected_revision=0)
    assert updated.license == "CC0-1.0" and updated.version == "2" and updated.revision == 1
    with pytest.raises(ConflictError):
        svc.update(ds.id, {"license": "MIT"}, expected_revision=0)
    with pytest.raises(DataInvalid):
        svc.update(ds.id, {"path": "elsewhere"})
    # unchanged values commit nothing
    same = svc.update(ds.id, {"license": "CC0-1.0"})
    assert same.revision == 1
    assert "CC0-1.0" in (workspace.paths.data / "DATASHEET.md").read_text(encoding="utf-8")
    with pytest.raises(DatasetNotFound):
        svc.get("D9")
    assert svc.get("d1").id == "D0001"


def test_rehash_after_a_change(svc: DatasetService, workspace: Workspace) -> None:
    folder = workspace.paths.data_processed / "clean"
    folder.mkdir(parents=True)
    (folder / "a.csv").write_text("1\n", encoding="utf-8")
    ds = svc.register("data/processed/clean", {"name": "Clean"}).dataset
    before = manifest_sha256(workspace.paths)
    same, changed = svc.rehash(ds.id)
    assert not changed and same.sha256 == ds.sha256
    (folder / "b.csv").write_text("2\n", encoding="utf-8")
    assert svc.status(svc.get(ds.id))["status"] == "changed"
    new, changed = svc.rehash(ds.id)
    assert changed and new.sha256 != ds.sha256 and new.files == 2 and new.revision == 1
    assert manifest_sha256(workspace.paths) != before
    assert svc.status(new)["status"] == "ok"


def test_remove_keeps_files(svc: DatasetService, workspace: Workspace, tmp_path: Path) -> None:
    f = tmp_path / "a.csv"
    f.write_text("1", encoding="utf-8")
    ds = svc.import_dataset(f, {"name": "A"}).dataset
    svc.remove(ds.id)
    assert svc.list() == [] and (workspace.root / ds.path / "a.csv").is_file()
    # the id is never handed out again
    again = svc.import_dataset(f, {"name": "B"}).dataset
    assert again.id == "D0002"
    assert svc.status(ds)["status"] == "ok"
    (workspace.root / ds.path / "a.csv").chmod(0o644)
    (workspace.root / ds.path / "a.csv").unlink()
    (workspace.root / ds.path).rmdir()
    assert svc.status(ds)["status"] == "missing"


def test_manifest_status_uses_the_cache(svc: DatasetService, workspace: Workspace, tmp_path: Path) -> None:
    src = make_folder(tmp_path / "src")
    svc.import_dataset(src, {"name": "Toy"})
    status = svc.manifest_status()
    assert status["exists"] and not status["stale"] and status["files"] == 3
    # an added file and a changed file are found without hashing the unchanged ones
    processed = workspace.paths.data_processed
    processed.mkdir(parents=True, exist_ok=True)
    (processed / "new.csv").write_text("n\n", encoding="utf-8")
    target = workspace.paths.data_raw / "toy"
    a = target / "train" / "a.csv"
    a.chmod(0o644)
    a.write_text("x,y\n9,9,9\n", encoding="utf-8")
    cache = hash_cache(workspace.paths)
    status = manifest_status(workspace.paths, cache)
    assert status["stale"] and status["added"] == ["processed/new.csv"]
    assert status["changed"] == ["raw/toy/train/a.csv"] and status["removed"] == []
    assert cache.hashed == 0
    refreshed = svc.refresh_manifest()
    assert not refreshed["stale"] and refreshed["files"] == 4
    # only the two new contents were hashed (the cache knows the others)
    lines = manifest_lines(workspace)
    assert lines["raw/toy/train/a.csv"] == hashlib.sha256(a.read_bytes()).hexdigest()


def test_reads_never_hash_unknown_files_and_a_check_does(
    svc: DatasetService, workspace: Workspace, tmp_path: Path
) -> None:
    """GET /datasets and GET /data/manifest read no file: after the workspace was copied to another
    computer (no hash cache) its files are 'unchecked' until a check hashes them."""
    src = make_folder(tmp_path / "src")
    ds = svc.import_dataset(src, {"name": "Toy"}).dataset
    hash_cache(workspace.paths).path.unlink()
    cache = hash_cache(workspace.paths)
    assert svc.status(ds, cache) == {"status": "unchecked", "files_now": 3, "bytes_now": ds.bytes}
    status = manifest_status(workspace.paths, cache)
    assert status["unchecked"] == ["raw/toy/README.txt", "raw/toy/train/a.csv", "raw/toy/train/b.csv"]
    assert status["counts"]["unchecked"] == 3 and status["changed"] == [] and not status["stale"]
    assert [d["status"] for d in svc.list_with_status()] == ["unchecked"]
    assert cache.hashed == 0 and not cache.path.exists()
    # an added file changes the count: 'changed' without reading anything
    extra = workspace.paths.data_raw / "toy" / "extra.csv"
    extra.write_text("e\n", encoding="utf-8")
    assert svc.status(ds)["status"] == "changed"
    extra.unlink()
    checked = svc.check_files()
    assert (
        checked["counts"] == {"added": 0, "changed": 0, "removed": 0, "unchecked": 0} and not checked["stale"]
    )
    assert svc.status(ds)["status"] == "ok"
    # touched only (same bytes): changed by stat until a check reads it; edited: changed for good
    readme = workspace.paths.data_raw / "toy" / "README.txt"
    os.utime(readme, ns=(readme.stat().st_atime_ns, readme.stat().st_mtime_ns + 10**9))
    a = workspace.paths.data_raw / "toy" / "train" / "a.csv"
    a.chmod(0o644)
    a.write_text("x,y\n5,6\n", encoding="utf-8")  # same size as before
    assert manifest_status(workspace.paths)["changed"] == ["raw/toy/README.txt", "raw/toy/train/a.csv"]
    assert svc.status(ds)["status"] == "changed"
    checked = svc.check_files()
    assert checked["changed"] == ["raw/toy/train/a.csv"] and checked["stale"]
    assert svc.status(ds)["status"] == "changed"


def test_edit_and_unregister_read_no_data_file(
    svc: DatasetService, workspace: Workspace, tmp_path: Path
) -> None:
    """A metadata edit or an unregistration changes no file: only DATASHEET.md is written again, so a
    cold hash cache does not turn `orange data edit` into hashing all the data under the lock."""
    ds = svc.import_dataset(make_folder(tmp_path / "src"), {"name": "Toy"}).dataset
    manifest = (workspace.paths.data / "MANIFEST.sha256").read_bytes()
    hash_cache(workspace.paths).path.unlink()
    svc.update(ds.id, {"license": "CC0-1.0"})
    sheet = (workspace.paths.data / "DATASHEET.md").read_text(encoding="utf-8")
    assert "CC0-1.0" in sheet and manifest_sha256(workspace.paths) in sheet
    svc.remove(ds.id)
    assert "Toy" not in (workspace.paths.data / "DATASHEET.md").read_text(encoding="utf-8")
    assert (workspace.paths.data / "MANIFEST.sha256").read_bytes() == manifest
    assert not hash_cache(workspace.paths).path.exists()  # nothing was hashed


def test_manifest_lists_links_without_following(
    svc: DatasetService, workspace: Workspace, tmp_path: Path
) -> None:
    outside = tmp_path / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    workspace.paths.data_processed.mkdir(parents=True, exist_ok=True)
    os.symlink(outside, workspace.paths.data_processed / "link.txt")
    status = svc.refresh_manifest()
    assert status["links"] == ["processed/link.txt"]
    assert "processed/link.txt" not in manifest_lines(workspace)


def test_read_only_workspace_refuses(svc: DatasetService, workspace: Workspace, tmp_path: Path) -> None:
    f = tmp_path / "a.csv"
    f.write_text("1", encoding="utf-8")
    workspace.read_only = True  # type: ignore[misc]
    try:
        with pytest.raises(Exception) as err:
            svc.import_dataset(f, {"name": "A"})
        assert getattr(err.value, "code", "") == "workspace.read_only"
    finally:
        workspace.read_only = False  # type: ignore[misc]


def test_registry_survives_a_reopen(svc: DatasetService, workspace: Workspace, tmp_path: Path) -> None:
    f = tmp_path / "a.csv"
    f.write_text("1", encoding="utf-8")
    svc.import_dataset(f, {"name": "A", "license": "MIT"})
    svc.update("D1", {"description": "Daily values"})
    root = workspace.root
    workspace.close()
    again = open_workspace(root)
    try:
        ds = DatasetService(again).get("D0001")
        assert ds.description == "Daily values" and ds.license == "MIT" and ds.revision == 1
    finally:
        again.close()


def test_dataset_events_trigger_snapshots(svc: DatasetService, workspace: Workspace, tmp_path: Path) -> None:
    f = tmp_path / "a.csv"
    f.write_text("1", encoding="utf-8")
    svc.import_dataset(f, {"name": "A"})
    events = [e for e in workspace.events.read_all() if e.type.startswith("dataset.")]
    assert snapshot_reason(events) == "Orange snapshot: dataset D0001 created"


# --- runs and the data manifest ---------------------------------------------------------------


def _run_source(root: Path, manifest: str | None) -> Path:
    root.mkdir(parents=True)
    record = {"exit_code": 0, "seeds": {"python": 1}}
    if manifest is not None:
        record["data_manifest_sha256"] = manifest
    (root / "run.json").write_text(json.dumps(record), encoding="utf-8")
    (root / "metrics.json").write_text(json.dumps({"acc": 0.5, "tag": root.name}), encoding="utf-8")
    return root


def test_run_data_manifest_status(svc: DatasetService, workspace: Workspace, tmp_path: Path) -> None:
    runs = ExperimentService(workspace)
    no_record = runs.import_run(_run_source(tmp_path / "r0", None)).run
    assert runs.data_manifest(no_record.id)["status"] == "not_recorded"
    early = runs.import_run(_run_source(tmp_path / "r1", "a" * 64)).run
    assert runs.data_manifest(early.id)["status"] == "no_manifest"
    f = tmp_path / "a.csv"
    f.write_text("1", encoding="utf-8")
    svc.import_dataset(f, {"name": "A"})
    current = manifest_sha256(workspace.paths)
    assert current is not None
    matching = runs.import_run(_run_source(tmp_path / "r2", current))
    assert "data_manifest_differs" not in matching.warnings
    assert runs.data_manifest(matching.run.id) == {"recorded": current, "current": current, "status": "match"}
    other = runs.import_run(_run_source(tmp_path / "r3", "c" * 64))
    assert "data_manifest_differs" in other.warnings
    assert runs.data_manifest(other.run.id)["status"] == "differs"
    assert runs.runs_data_differs() == sorted([early.id, other.run.id])
