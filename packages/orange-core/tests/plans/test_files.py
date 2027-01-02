"""``contract.yaml``: the locked plan in the folder of its experiment (``orange_core.plans.files``)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import jsonschema
import pytest
from orange_core.history import list_snapshots
from orange_core.plans import PlanService
from orange_core.plans import files as plan_files
from orange_core.plans.files import subscribe_plan_files, write_plan_files
from orange_core.points.service import PointService
from orange_core.snapshots import snapshot, subscribe_snapshots
from orange_core.venues.reader import strict_load
from orange_core.workspace import Workspace, init_workspace

from .example_plan import PLAN, add_point, lock, plan

SCHEMA = Path(__file__).resolve().parents[4] / "schemas" / "experiments" / "contract.schema.json"


@pytest.fixture
def ws(workspace: Workspace) -> Workspace:
    subscribe_plan_files(workspace)
    return workspace


@pytest.fixture
def pid(ws: Workspace) -> str:
    return add_point(ws)


def _folder(ws: Workspace, pid: str) -> Path:
    return ws.root / ws.state.plans.of(pid).versions[0].dir


def _state(ws: Workspace, pid: str) -> str:
    current = PlanService(ws).view(pid).current
    assert current is not None
    return current.file


def test_every_version_is_a_file_with_the_checksum_of_its_event(ws: Workspace, pid: str) -> None:
    lock(ws, pid)
    plan_now = lock(ws, pid, plan(seeds=5), reason="more seeds")
    folder = _folder(ws, pid)
    assert sorted(p.name for p in folder.iterdir()) == ["contract-v1.yaml", "contract-v2.yaml", "contract.yaml"]
    for version in plan_now.versions:
        data = (folder / f"contract-v{version.version}.yaml").read_bytes()
        assert hashlib.sha256(data).hexdigest() == version.sha256
    assert (folder / "contract.yaml").read_bytes() == (folder / "contract-v2.yaml").read_bytes()
    assert _state(ws, pid) == "ok"
    if os.name == "posix":
        assert (folder / "contract.yaml").stat().st_mode & 0o777 == 0o644


def test_the_text_reads_back_as_it_was_written(ws: Workspace, pid: str) -> None:
    content = plan(
        hypothesis="第一行: 稀疏注意力\n- not a list\n# not a comment",
        baselines=[{"name": "yes", "note": "  C:\\new \"quoted\" | {x}: [y]  "}, {"name": "2024"}],
        datasets=[{"name": "null"}, {"name": "- dash"}, {"name": "'q' & *a"}],
        seeds="none",
        ablations=[],
    )
    lock(ws, pid, content)
    locked = lock(ws, pid, {**content, "stop": "Later."}, reason="版本二")
    data = (_folder(ws, pid) / "contract.yaml").read_bytes()
    doc = strict_load(data)
    assert list(doc)[:7] == ["schema_version", "point", "title", "version", "locked_at", "reason", "hypothesis"]
    assert doc["hypothesis"] == content["hypothesis"] and doc["reason"] == "版本二" and doc["version"] == 2
    assert doc["baselines"] == [{"name": "yes", "note": 'C:\\new "quoted" | {x}: [y]'}, {"name": "2024"}]
    assert [d["name"] for d in doc["datasets"]] == ["null", "- dash", "'q' & *a"] and doc["seeds"] == "none"
    assert "ablations" not in doc and "budget" not in doc and "method" not in doc  # empty: left out
    assert doc["locked_at"] == locked.versions[1].locked_at.strftime("%Y-%m-%dT%H:%M:%SZ")
    jsonschema.validate(doc, json.loads(SCHEMA.read_text("utf-8")))
    assert "稀疏注意力".encode() in data and str(ws.root).encode() not in data


def test_missing_and_older_files_are_written_again(ws: Workspace, pid: str) -> None:
    lock(ws, pid)
    first = (_folder(ws, pid) / "contract.yaml").read_bytes()
    lock(ws, pid, plan(seeds=5), reason="more seeds")
    folder = _folder(ws, pid)
    second = (folder / "contract.yaml").read_bytes()
    (folder / "contract.yaml").write_bytes(first)
    (folder / "contract-v1.yaml").unlink()
    assert _state(ws, pid) == "missing"
    write_plan_files(ws)
    assert (folder / "contract.yaml").read_bytes() == second and (folder / "contract-v1.yaml").read_bytes() == first
    shutil.rmtree(folder)
    write_plan_files(ws)
    assert (folder / "contract.yaml").read_bytes() == second and _state(ws, pid) == "ok"


def test_a_file_changed_by_hand_is_left_alone(ws: Workspace, pid: str) -> None:
    lock(ws, pid)
    contract = _folder(ws, pid) / "contract.yaml"
    contract.write_bytes(contract.read_bytes() + b"# my note\n")
    mine = contract.read_bytes()
    lock(ws, pid, plan(seeds=5), reason="more seeds")
    write_plan_files(ws)
    assert contract.read_bytes() == mine and _state(ws, pid) == "changed"
    assert (contract.parent / "contract-v2.yaml").is_file()
    current = PlanService(ws).view(pid).current
    assert current is not None and current.plan.seeds == 5


@pytest.mark.skipif(os.name != "posix", reason="links")
def test_links_are_not_followed(ws: Workspace, pid: str, tmp_path: Path) -> None:
    locked = lock(ws, pid)
    folder = _folder(ws, pid)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "contract.yaml").write_text(locked.versions[0].contract, encoding="utf-8")
    (folder / "contract.yaml").unlink()
    (folder / "contract.yaml").symlink_to(outside / "contract.yaml")
    lock(ws, pid, plan(seeds=5), reason="more seeds")
    assert (folder / "contract.yaml").is_symlink() and _state(ws, pid) == "changed"

    shutil.rmtree(folder)
    folder.symlink_to(outside, target_is_directory=True)
    write_plan_files(ws)
    assert [p.name for p in outside.iterdir()] == ["contract.yaml"] and _state(ws, pid) == "missing"
    points = PointService(ws)
    points.archive(pid)
    points.purge(pid)
    assert (outside / "contract.yaml").read_text("utf-8") == locked.versions[0].contract


def test_line_ends_that_git_converted_are_no_change_by_hand(ws: Workspace, pid: str) -> None:
    lock(ws, pid)
    folder = _folder(ws, pid)
    for file in folder.iterdir():
        file.write_bytes(file.read_bytes().replace(b"\n", b"\r\n"))
    assert _state(ws, pid) == "ok"
    second = lock(ws, pid, plan(seeds=5), reason="more seeds").versions[1].contract
    assert (folder / "contract.yaml").read_bytes() == second.encode("utf-8") and _state(ws, pid) == "ok"
    assert b"\r" not in (folder / "contract-v1.yaml").read_bytes()
    for file in folder.iterdir():
        file.write_bytes(file.read_bytes().replace(b"\n", b"\r\n"))
    points = PointService(ws)
    points.archive(pid)
    points.purge(pid)
    assert list(folder.iterdir()) == []


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs POSIX permissions, not root")
def test_a_file_that_orange_cannot_reach_was_not_changed_by_hand(
    ws: Workspace, pid: str, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    lock(ws, pid)
    contract = _folder(ws, pid) / "contract.yaml"
    contract.chmod(0)
    try:
        assert _state(ws, pid) == "missing"
        write_plan_files(ws)
        assert "contract.yaml" in caplog.text
    finally:
        contract.chmod(0o644)
    assert _state(ws, pid) == "ok"

    # the whole folder "experiments" lies on another disk: no file of the plan was ever written
    elsewhere = tmp_path / "disk"
    (ws.root / "experiments").rename(elsewhere)
    (ws.root / "experiments").symlink_to(elsewhere, target_is_directory=True)
    caplog.clear()
    other = add_point(ws, "Another idea")
    lock(ws, other)
    assert _state(ws, other) == "missing" and "contract.yaml" in caplog.text
    assert not _folder(ws, other).exists()


def test_a_disk_error_keeps_the_lock_and_is_made_up_for(
    ws: Workspace, pid: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    write = plan_files.atomic_write_text

    def full(path: Path, text: str) -> None:
        if "E0001" in str(path):
            raise OSError(28, "No space left on device")
        write(path, text)

    with monkeypatch.context() as patch:
        patch.setattr(plan_files, "atomic_write_text", full)
        locked = lock(ws, pid)
        assert len(locked.versions) == 1 and _state(ws, pid) == "missing"
        other = add_point(ws, "Another idea")
        lock(ws, other)
        shutil.rmtree(_folder(ws, other))
        write_plan_files(ws)  # as on opening: the other plan is written all the same
        assert _state(ws, other) == "ok" and _state(ws, pid) == "missing"
    PlanService(ws).judge(pid, "unclear")  # the next commit about the plan
    assert _state(ws, pid) == "ok"


def test_deleting_the_point_removes_only_unchanged_files(ws: Workspace, pid: str) -> None:
    lock(ws, pid)
    lock(ws, pid, plan(seeds=5), reason="more seeds")
    folder = _folder(ws, pid)
    (folder / "contract-v1.yaml").write_text("mine: true\n", encoding="utf-8")
    (folder / "notes.md").write_text("mine", encoding="utf-8")
    points = PointService(ws)
    points.archive(pid)
    points.purge(pid)
    assert sorted(p.name for p in folder.iterdir()) == ["contract-v1.yaml", "notes.md"]
    assert "E0001" in ws.state.experiments.experiments


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_the_files_are_in_the_git_version_of_the_lock(tmp_path: Path, orange_home: Path) -> None:
    ws = init_workspace(tmp_path / "ws", name="t", git=True, strict_reducers=True)
    taken: list[str] = []

    def take(root: Path, message: str) -> str:
        taken.append(message)
        return snapshot(root, message)

    def tracked() -> set[str]:
        out = subprocess.run(["git", "ls-files"], cwd=ws.root, text=True, capture_output=True, check=True)
        return {line for line in out.stdout.splitlines() if "contract" in line}

    def settle() -> None:
        import threading

        for thread in threading.enumerate():
            if thread.name == f"orange-snapshot-{ws.id}":
                thread.join(30)

    try:
        pid = add_point(ws)
        subscribe_plan_files(ws)
        subscribe_snapshots(ws, run=take)
        saved = PlanService(ws).save_draft(pid, PLAN, draft_seq=0)
        settle()
        assert taken == []  # a saved draft makes no version
        PlanService(ws).lock(pid, draft_seq=saved.draft_seq, plan_seq=0)
        settle()
        folder = ws.state.plans.of(pid).versions[0].dir
        assert tracked() == {f"{folder}/contract.yaml", f"{folder}/contract-v1.yaml"}
        assert list_snapshots(ws.root)[1][0].reasons == [{"kind": "plan", "subject": pid, "value": "locked"}]
        PlanService(ws).judge(pid, "reached")
        settle()
        assert taken == [f"Orange snapshot: plan {pid} locked", f"Orange snapshot: plan {pid} answered"]
        points = PointService(ws)
        points.archive(pid)
        points.purge(pid)
        settle()
        assert tracked() == set()
    finally:
        ws.close()
