"""Skills routes: overrides, diff, keep, scripts and consent (routes/skills.py)."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest
from orange_core import resources


@pytest.fixture
def temp_builtin(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """A temporary ``content/skills`` (real locales linked in), so builtins can be changed/removed."""
    real_locales = resources.locales_root()
    content = tmp_path / "content"
    (content / "skills").mkdir(parents=True)
    (content / "locales").symlink_to(real_locales, target_is_directory=True)
    monkeypatch.setenv(resources.ENV_CONTENT_ROOT, str(content))
    resources.clear_cache()
    yield content / "skills"
    monkeypatch.delenv(resources.ENV_CONTENT_ROOT, raising=False)
    resources.clear_cache()


@pytest.fixture
def no_tex(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub the TeX/Docker engine report so the doctor route never probes the host (as test_doctor_tex)."""
    import orange_core.papers.engine as engine_mod
    from orange_server.routes import doctor

    def fake_report(which: Any = None) -> dict[str, Any]:
        return {"engines": [], "auto": {}, "usable": []}

    monkeypatch.setattr(engine_mod, "engine_report", fake_report)
    monkeypatch.setattr(doctor, "_tex_report_cache", None)


def make_builtin(root: Path, name: str = "review") -> Path:
    skill = root / name
    skill.mkdir(parents=True, exist_ok=True)
    (skill / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: builtin {name}\n---\nBody of {name}.\n", encoding="utf-8"
    )
    return skill


def make_script_skill(root: Path, name: str = "runner") -> Path:
    skill = root / name
    (skill / "scripts").mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: a skill with scripts\n---\nBody.\n", encoding="utf-8"
    )
    (skill / "scripts" / "x.py").write_text("print('x')\n", encoding="utf-8")
    return skill


def test_override_diff_keep_flow(api: Any, temp_builtin: Path) -> None:
    builtin = make_builtin(temp_builtin)
    added = api.post("/api/skills/review/override", {"scope": "user"})
    assert added.status_code == 201, added.text
    assert added.json()["layer"] == "user" and added.json()["origin"]["kind"] == "builtin"

    overrides = api.get("/api/skills/overrides").json()["items"]
    row = next(o for o in overrides if o["name"] == "review")
    assert row["builtin_changed"] is False and row["builtin_removed"] is False

    diff = api.get("/api/skills/review/diff", params={"scope": "user"}).json()
    assert diff["builtin_changed"] is False and diff["diff"] == ""

    (builtin / "SKILL.md").write_text(
        (builtin / "SKILL.md").read_text(encoding="utf-8") + "\nUpstream change.\n", encoding="utf-8"
    )
    overrides = api.get("/api/skills/overrides").json()["items"]
    assert next(o for o in overrides if o["name"] == "review")["builtin_changed"] is True
    diff = api.get("/api/skills/review/diff", params={"scope": "user"}).json()
    assert diff["builtin_changed"] is True and diff["upstream_diff"]

    kept = api.post("/api/skills/review/keep", {"scope": "user"})
    assert kept.status_code == 200, kept.text
    assert kept.json()["builtin_changed"] is False and kept.json()["upstream_diff"] == ""

    followed = api.post("/api/skills/review/override", {"scope": "user", "overwrite": True})
    assert followed.status_code == 201, followed.text


def test_override_conflict_and_not_found(api: Any, temp_builtin: Path, err: Any) -> None:
    make_builtin(temp_builtin)
    assert api.post("/api/skills/review/override", {"scope": "user"}).status_code == 201
    err(api.post("/api/skills/review/override", {"scope": "user"}), 409, "skills.exists")
    err(api.post("/api/skills/nope/override", {"scope": "user"}), 404, "skills.not_found")
    err(api.get("/api/skills/nope/diff", params={"scope": "user"}), 404, "skills.not_found")
    # an explicit project scope without a workspace is a usage error, not a missing skill
    err(api.get("/api/skills/review/diff", params={"scope": "project"}), 422, "skills.no_workspace")


def test_keep_removed_builtin(api: Any, temp_builtin: Path, err: Any) -> None:
    builtin = make_builtin(temp_builtin)
    api.post("/api/skills/review/override", {"scope": "user"})
    shutil.rmtree(builtin)
    err(api.post("/api/skills/review/keep", {"scope": "user"}), 409, "skills.builtin_removed")


def test_scripts_confirm_revoke(api: Any, tmp_path: Path, err: Any) -> None:
    src = make_script_skill(tmp_path / "src")
    added = api.post("/api/skills", {"path": str(src), "scope": "user"})
    assert added.status_code == 201, added.text
    assert added.json()["requires_confirmation"] is True

    listing = api.get("/api/skills/runner/scripts", params={"scope": "user"}).json()
    assert "scripts/x.py" in listing["script_files"]
    assert listing["files_sha256"] and listing["scripts_confirmed"] is False

    confirmed = api.post(
        "/api/skills/runner/confirm", {"scope": "user", "expected_sha256": listing["files_sha256"]}
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["scripts_confirmed"] is True

    # the files changed since the user looked: a stale expected hash is refused
    (Path(confirmed.json()["path"]) / "scripts" / "x.py").write_text("print('changed')\n", encoding="utf-8")
    err(
        api.post("/api/skills/runner/confirm", {"scope": "user", "expected_sha256": listing["files_sha256"]}),
        409,
        "skills.changed",
    )

    revoked = api.delete("/api/skills/runner/confirm", params={"scope": "user"})
    assert revoked.status_code == 200 and revoked.json() == {"revoked": True}
    again = api.delete("/api/skills/runner/confirm", params={"scope": "user"})
    assert again.json() == {"revoked": False}


def test_scope_resolution_prefers_project(api: Any, ws_id: str, temp_builtin: Path) -> None:
    make_builtin(temp_builtin)
    api.post("/api/skills/review/override", {"scope": "user"})
    api.post("/api/skills/review/override", {"scope": "project", "workspace": ws_id})
    diff = api.get("/api/skills/review/diff", params={"workspace": ws_id}).json()
    assert diff["scope"] == "project"  # nearest writable layer with the skill
    scripts_ws = api.get("/api/skills/review/scripts", params={"workspace": ws_id})
    assert scripts_ws.status_code == 200


def test_mutations_need_the_client_header(client: Any, state: Any, temp_builtin: Path) -> None:
    make_builtin(temp_builtin)
    bearer = {"Authorization": f"Bearer {state.auth.token}"}
    r = client.post("/api/skills/review/override", json={"scope": "user"}, headers=bearer)
    assert r.status_code == 403 and r.json()["error"]["code"] == "security.client_header_missing"
    # GET is not a mutation
    assert client.get("/api/skills/overrides", headers=bearer).status_code == 200


def _change_builtin(temp_builtin: Path) -> None:
    path = temp_builtin / "review" / "SKILL.md"
    path.write_text(path.read_text(encoding="utf-8") + "\nUpstream change.\n", encoding="utf-8")


def test_doctor_skill_overrides_check(api: Any, temp_builtin: Path, no_tex: None) -> None:
    make_builtin(temp_builtin)
    api.post("/api/skills/review/override", {"scope": "user"})
    check = next(c for c in api.get("/api/doctor").json()["checks"] if c["id"] == "skill_overrides")
    assert check["status"] == "ok" and check["code"] is None

    _change_builtin(temp_builtin)
    doctor = api.get("/api/doctor").json()
    check = next(c for c in doctor["checks"] if c["id"] == "skill_overrides")
    assert check["status"] == "warn"
    assert check["code"] == "doctor.skill_overrides_changed"
    assert "review" in check["details"]["names"]
    assert "review" in check["message"]


def test_doctor_names_own_prompts_that_are_not_used(
    api: Any, ws_id: str, ow: Any, orange_home: Path, no_tex: None
) -> None:
    """An explorer prompt written for an older Orange lacks what the built-in one has got since."""
    from orange_core.resources import prompts_root

    def checks(lang: str = "en") -> list[dict[str, Any]]:
        answer = api.get(f"/api/doctor?workspace={ws_id}&locale={lang}").json()
        return [c for c in answer["checks"] if c["id"] == "own_prompts"]

    text = (prompts_root() / "explorer" / "gap.md").read_text(encoding="utf-8")
    own, mine = ow.workspace.paths.prompts_dir / "explorer" / "gap.md", orange_home / "prompts" / "explorer" / "gap.md"
    for path in (own, mine):
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding="utf-8")
    assert checks() == []  # they fit
    old = text.replace("{{ researcher_notes }}", "").replace("researcher_notes", "my_notes", 1) + "{{ my_notes }}"
    own.write_text(old, encoding="utf-8")
    (check,) = checks()
    assert (check["status"], check["code"]) == ("warn", "doctor.own_prompts_ignored")
    assert check["details"]["workspace_id"] == ws_id
    wanted = "explorer/gap.md: researcher_notes is missing in its variables and its text; Orange does not fill in my_notes"
    assert check["details"]["problems"] == [wanted] and wanted in check["message"]
    own.write_text(text.replace("{{ researcher_notes }}", ""), encoding="utf-8")
    assert checks()[0]["details"]["problems"] == [
        "explorer/gap.md: researcher_notes must stand both in its variables and in its text"
    ]
    mine.write_text("no front matter", encoding="utf-8")
    home, project = checks("zh-CN")
    assert "workspace_id" not in home["details"] and home["details"]["problems"] == ["explorer/gap.md: 无法读取，或者放错了文件夹"]
    assert len(project["details"]["problems"]) == 1  # the other one is not repeated for every project


def test_doctor_workspace_skill_overrides_check(
    api: Any, ws_id: str, temp_builtin: Path, no_tex: None
) -> None:
    make_builtin(temp_builtin)
    api.post("/api/skills/review/override", {"scope": "project", "workspace": ws_id})
    _change_builtin(temp_builtin)
    doctor = api.get("/api/doctor", params={"workspace": ws_id}).json()
    checks = [
        c
        for c in doctor["checks"]
        if c["id"] == "skill_overrides" and c["details"].get("workspace_id") == ws_id
    ]
    assert checks and checks[0]["status"] == "warn" and "review" in checks[0]["details"]["names"]


def test_doctor_removed_builtin_is_info_not_warn(api: Any, temp_builtin: Path, no_tex: None) -> None:
    builtin = make_builtin(temp_builtin)
    api.post("/api/skills/review/override", {"scope": "user"})
    shutil.rmtree(builtin)  # the builtin no longer ships; the copy stays in use
    check = next(c for c in api.get("/api/doctor").json()["checks"] if c["id"] == "skill_overrides")
    assert check["status"] == "info"
    assert check["code"] == "doctor.skill_overrides_removed"
    assert "review" in check["details"]["names"]
