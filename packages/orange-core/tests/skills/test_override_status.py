"""Builtin-override status, keep, script listing and consent changes (plan §5.8, §5.17 item 9)."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from orange_core.errors import ReadOnlyWorkspace
from orange_core.skills import (
    SIDECAR_FILE,
    SkillBuiltinRemoved,
    SkillChanged,
    SkillNotFound,
    SkillScope,
    SkillUnsafeSource,
    add_skill,
    builtin_override_status,
    builtin_update_diff,
    confirm_scripts,
    get_skill,
    keep_override,
    override_builtin,
    revoke_scripts,
    skill_scripts,
)
from orange_core.skills.consent import read_consents
from orange_core.workspace import Workspace


def _edit(skill_dir: Path, marker: str) -> None:
    path = skill_dir / "SKILL.md"
    path.write_text(path.read_text(encoding="utf-8") + f"\n{marker}\n", encoding="utf-8")


def test_status_lists_changed_removed_and_locally_modified(
    workspace: Workspace, builtin_skills: Path, make_skill: Callable[..., Path]
) -> None:
    builtin = make_skill(builtin_skills, "review", description="builtin review")
    override_builtin("review", "project", workspace)
    override_builtin("review", "user")

    statuses = builtin_override_status(workspace)
    assert len(statuses) == 2
    by_scope = {s.scope: s for s in statuses}
    proj, user = by_scope[SkillScope.PROJECT], by_scope[SkillScope.USER]
    assert not proj.builtin_changed and not proj.builtin_removed and not proj.locally_modified
    assert proj.active and not user.active  # the project copy shadows the user copy
    assert proj.builtin_name == "review" and proj.current_orange_version

    _edit(builtin, "upstream change")
    assert all(s.builtin_changed for s in builtin_override_status(workspace))

    _edit(workspace.paths.skills_dir / "review", "local edit")
    proj = next(s for s in builtin_override_status(workspace) if s.scope is SkillScope.PROJECT)
    assert proj.locally_modified and proj.builtin_changed

    shutil.rmtree(builtin)
    statuses = builtin_override_status(workspace)
    assert all(s.builtin_removed and s.builtin_changed for s in statuses)


def test_status_without_workspace_lists_only_user(
    orange_home: Path, builtin_skills: Path, make_skill: Callable[..., Path]
) -> None:
    make_skill(builtin_skills, "review")
    override_builtin("review", "user")
    statuses = builtin_override_status()
    assert [s.scope for s in statuses] == [SkillScope.USER]
    assert statuses[0].active


def test_status_skips_invalid_sidecars(
    workspace: Workspace, builtin_skills: Path, make_skill: Callable[..., Path]
) -> None:
    make_skill(builtin_skills, "review")
    override_builtin("review", "project", workspace)
    broken = make_skill(workspace.paths.skills_dir, "broken")
    (broken / SIDECAR_FILE).write_text("{ not json", encoding="utf-8")
    statuses = builtin_override_status(workspace)
    assert [s.name for s in statuses] == ["review"]  # the broken sidecar is skipped, not raised


def test_keep_clears_builtin_changed_and_leaves_files(
    workspace: Workspace, builtin_skills: Path, make_skill: Callable[..., Path]
) -> None:
    builtin = make_skill(builtin_skills, "review")
    info = override_builtin("review", "project", workspace)
    copy = info.path
    _edit(copy, "my local edit")
    edited = (copy / "SKILL.md").read_bytes()
    _edit(builtin, "upstream change")
    before = builtin_update_diff("review", "project", workspace)
    assert before.builtin_changed and before.locally_modified and before.upstream_diff

    after = keep_override("review", "project", workspace)
    assert not after.builtin_changed and after.upstream_diff == ""
    assert after.locally_modified  # the copy still differs from the current builtin
    assert (copy / "SKILL.md").read_bytes() == edited  # the copy's own files are untouched
    # a later diff agrees
    again = builtin_update_diff("review", "project", workspace)
    assert not again.builtin_changed and again.upstream_diff == ""


def test_keep_refuses_read_only_workspace(
    workspace: Workspace, builtin_skills: Path, make_skill: Callable[..., Path]
) -> None:
    make_skill(builtin_skills, "review")
    override_builtin("review", "project", workspace)
    workspace.read_only = True
    workspace.events.read_only = True
    with pytest.raises(ReadOnlyWorkspace):
        keep_override("review", "project", workspace)


def test_keep_refuses_removed_builtin(
    workspace: Workspace, builtin_skills: Path, make_skill: Callable[..., Path]
) -> None:
    builtin = make_skill(builtin_skills, "review")
    override_builtin("review", "project", workspace)
    shutil.rmtree(builtin)
    with pytest.raises(SkillBuiltinRemoved):
        keep_override("review", "project", workspace)


def test_keep_refuses_missing_copy(workspace: Workspace, builtin_skills: Path) -> None:
    with pytest.raises(SkillNotFound):
        keep_override("nope", "project", workspace)


def test_skill_scripts_lists_paths_and_hash(
    orange_home: Path, tmp_path: Path, make_skill: Callable[..., Path]
) -> None:
    src = make_skill(tmp_path, "runner", files={"scripts/x.py": "print('x')", "notes.md": "hi"})
    info = add_skill(src, "user")
    listing = skill_scripts("runner", "user")
    assert listing.name == "runner" and listing.path == info.path
    assert "scripts/x.py" in listing.script_files
    assert "notes.md" not in listing.script_files
    assert listing.script_files == sorted(listing.script_files)
    assert listing.files_sha256 and not listing.has_symlinks and not listing.scripts_confirmed


def test_confirm_with_expected_sha_and_revoke(
    orange_home: Path, tmp_path: Path, make_skill: Callable[..., Path]
) -> None:
    src = make_skill(tmp_path, "runner", files={"scripts/x.py": "print('x')"})
    info = add_skill(src, "user")
    listing = skill_scripts("runner", "user")
    confirmed = confirm_scripts("runner", "user", expected_sha256=listing.files_sha256)
    assert confirmed.scripts_confirmed and not confirmed.requires_confirmation
    assert skill_scripts("runner", "user").scripts_confirmed
    # the files changed since the user looked: a stale expected hash is refused
    (info.path / "scripts" / "x.py").write_text("print('changed')", encoding="utf-8")
    with pytest.raises(SkillChanged):
        confirm_scripts("runner", "user", expected_sha256=listing.files_sha256)
    # without an expected hash the current files are confirmed as usual
    assert confirm_scripts("runner", "user").scripts_confirmed
    # revoke withdraws the confirmation
    assert revoke_scripts("runner", "user") is True
    assert get_skill("runner").requires_confirmation
    assert revoke_scripts("runner", "user") is False


def test_revoke_missing_skill(orange_home: Path) -> None:
    with pytest.raises(SkillNotFound):
        revoke_scripts("nope", "user")


def test_symlinked_project_skill_is_refused(
    workspace: Workspace, builtin_skills: Path, make_skill: Callable[..., Path], orange_home: Path
) -> None:
    """A project skill folder that is a symlink to another skill must not be written / read / confirmed."""
    make_skill(builtin_skills, "y", description="builtin y")
    user_y = override_builtin("y", "user").path
    sidecar_before = (user_y / SIDECAR_FILE).read_bytes()
    skill_before = (user_y / "SKILL.md").read_bytes()
    project_lib = workspace.paths.skills_dir
    project_lib.mkdir(parents=True, exist_ok=True)
    (project_lib / "y").symlink_to(user_y, target_is_directory=True)

    for fn in (
        lambda: keep_override("y", "project", workspace),
        lambda: builtin_update_diff("y", "project", workspace),
        lambda: skill_scripts("y", "project", workspace),
        lambda: confirm_scripts("y", "project", workspace),
        lambda: revoke_scripts("y", "project", workspace),
        lambda: override_builtin("y", "project", workspace, overwrite=True),
    ):
        with pytest.raises(SkillUnsafeSource):
            fn()

    assert (user_y / SIDECAR_FILE).read_bytes() == sidecar_before  # y untouched
    assert (user_y / "SKILL.md").read_bytes() == skill_before
    assert read_consents().consents == {}
    assert [s.name for s in builtin_override_status(workspace)] == ["y"]  # the symlink is skipped


def test_skill_scripts_uses_one_stable_snapshot(
    orange_home: Path, tmp_path: Path, make_skill: Callable[..., Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    import orange_core.skills.manage as manage_mod
    from orange_core.skills.integrity import strict_tree_hash

    info = add_skill(make_skill(tmp_path, "runner", files={"scripts/x.py": "print('x')"}), "user")
    original_scan = manage_mod.scan_skill_files
    calls = {"n": 0}

    def scanning(skill_dir: Path) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:  # a script appears mid-read: the first snapshot is stale
            (skill_dir / "scripts" / "late.py").write_text("print('late')", encoding="utf-8")
        return original_scan(skill_dir)

    monkeypatch.setattr(manage_mod, "scan_skill_files", scanning)
    listing = skill_scripts("runner", "user")
    assert "scripts/late.py" in listing.script_files
    assert listing.files_sha256 == strict_tree_hash(info.path)  # matches the final tree


def test_skill_scripts_that_keeps_changing_is_refused(
    orange_home: Path, tmp_path: Path, make_skill: Callable[..., Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    import orange_core.skills.manage as manage_mod

    add_skill(make_skill(tmp_path, "runner", files={"scripts/x.py": "print('x')"}), "user")
    original_scan = manage_mod.scan_skill_files
    calls = {"n": 0}

    def scanning(skill_dir: Path) -> Any:
        calls["n"] += 1
        (skill_dir / "scripts" / f"new{calls['n']}.py").write_text("print()", encoding="utf-8")
        return original_scan(skill_dir)

    monkeypatch.setattr(manage_mod, "scan_skill_files", scanning)
    with pytest.raises(SkillChanged):
        skill_scripts("runner", "user")
