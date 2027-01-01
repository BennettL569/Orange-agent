"""``orange import`` / ``migrate`` / ``cache`` / ``history`` / ``rollback`` (plan §5.19, §7, §8 Q17), in en
and zh-CN. ``import`` and ``migrate`` run locally on real workspaces; ``cache``, ``history`` and ``rollback``
talk to a mocked server."""

from __future__ import annotations

import json
import zipfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from orange_cli import sdk
from orange_cli.commands.maintenance import parse_size
from orange_cli.state import CliError
from orange_cli.testing import FakeServer, make_workspace, run_cli
from orange_core import config as config_mod
from orange_core import workspace as workspace_mod
from orange_core.archive import export_workspace
from orange_core.config import read_toml
from orange_core.events import Actor
from orange_core.explore.jobs import JobService
from orange_core.i18n import t
from orange_core.migrations import Migration
from orange_core.points import PointService
from orange_core.workspace import init_workspace, unregister_workspace

LOCALES = ["en", "zh-CN"]
USER = Actor.user("cli")
COMMIT = "0123456789abcdef0123456789abcdef01234567"


@pytest.fixture(autouse=True)
def _no_spawn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sdk, "spawn_server", lambda home: pytest.fail("the CLI must not spawn a server here"))
    monkeypatch.delenv("ORANGE_LOCALE", raising=False)


def _archive(tmp_path: Path, *, running_job: bool = False, forget: bool = False) -> tuple[Path, str]:
    """An ``orange export`` archive of a small workspace (with a running job when asked)."""
    ws = init_workspace(tmp_path / "orig", name="Thesis", git=False)
    try:
        PointService(ws).add_user_point("An idea to carry over", actor=USER)
        if running_job:
            jobs = JobService(ws)
            job = jobs.create("verify", {}, actor=USER)
            jobs.set_state(job.id, "running", actor=Actor.system("test"))
        ws_id = ws.id
    finally:
        ws.close()
    archive = tmp_path / "thesis.orange.zip"
    export_workspace(ws.root, archive, manifest={"workspace_id": ws_id, "name": "Thesis"})
    if forget:  # like an archive that comes from another computer
        unregister_workspace(ws_id)
    return archive, ws_id


# ============================================================================================
# import
# ============================================================================================


@pytest.mark.parametrize("lang", LOCALES)
def test_import_restores_a_workspace(tmp_path: Path, orange_home: Path, lang: str) -> None:
    archive, ws_id = _archive(tmp_path, running_job=True, forget=True)
    dest = tmp_path / "restored"
    result = run_cli(["import", str(archive), str(dest), "--lang", lang])
    assert result.exit_code == 0, result.output
    out = result.output
    assert t("cli.import.id", lang, id=ws_id) in out  # unknown on this computer: the id is kept
    assert t("cli.import.new_id.registered", lang) not in out
    assert t("cli.import.jobs_marked", lang, count=1, ids="J0001") in out
    assert t("cli.import.next", lang, path=str(dest.resolve())) in out
    assert (dest / "orange.toml").is_file()
    assert read_toml(dest / "orange.toml")["project"]["workspace_id"] == ws_id


def test_import_json_gives_a_new_id_when_the_original_is_known(tmp_path: Path, orange_home: Path) -> None:
    archive, ws_id = _archive(tmp_path)
    result = run_cli(["--json", "import", str(archive), str(tmp_path / "copy"), "--no-git"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["id_changed"] is True and data["id_reason"] == "registered"
    assert data["from_workspace_id"] == ws_id and data["workspace_id"] != ws_id
    assert data["files"] > 0 and data["jobs_marked"] == [] and data["git"] == "skipped"
    assert read_toml(tmp_path / "copy" / "orange.toml")["project"]["workspace_id"] == data["workspace_id"]
    # the text output says why the id changed
    again = run_cli(["import", str(archive), str(tmp_path / "copy2"), "--no-git", "--lang", "zh-CN"])
    assert t("cli.import.new_id.registered", "zh-CN") in again.output


@pytest.mark.parametrize("lang", LOCALES)
def test_import_refuses_an_existing_folder_and_unsafe_archives(
    tmp_path: Path, orange_home: Path, lang: str
) -> None:
    archive, _ = _archive(tmp_path, forget=True)
    taken = tmp_path / "taken"
    taken.mkdir()
    (taken / "mine.txt").write_text("keep me", encoding="utf-8")
    result = run_cli(["import", str(archive), str(taken), "--lang", lang])
    assert result.exit_code == 1
    assert t("errors.import.destination_exists", lang, path=str(taken.resolve())) in result.output
    assert (taken / "mine.txt").read_text(encoding="utf-8") == "keep me"

    evil = tmp_path / "evil.orange.zip"
    with zipfile.ZipFile(archive) as src, zipfile.ZipFile(evil, "w") as dst:
        for item in src.infolist():
            dst.writestr(item, src.read(item))
        dst.writestr("orig/../../escaped.txt", "outside")
    result = run_cli(["--json", "import", str(evil), str(tmp_path / "evil")])
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"]["code"] == "import.unsafe_member"
    assert not (tmp_path / "evil").exists() and not (tmp_path.parent / "escaped.txt").exists()

    result = run_cli(["import", str(archive), str(tmp_path / "small"), "--max-size", "1K", "--lang", lang])
    assert result.exit_code == 1
    assert t("errors.import.too_large", lang) in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_an_unsafe_member_is_explained_in_words(tmp_path: Path, orange_home: Path, lang: str) -> None:
    """The reason is a catalog label (``errors.import.unsafe_member.reason.<code>``), never a raw code."""
    import stat

    archive, _ = _archive(tmp_path, forget=True)
    with zipfile.ZipFile(archive) as src:
        root = json.loads(src.read("orange-export.json"))["root"]
    evil = tmp_path / "link.orange.zip"
    with zipfile.ZipFile(archive) as src, zipfile.ZipFile(evil, "w") as dst:
        for item in src.infolist():
            dst.writestr(item, src.read(item))
        link = zipfile.ZipInfo(f"{root}/x")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        dst.writestr(link, "/etc/passwd")
    result = run_cli(["import", str(evil), str(tmp_path / "evil"), "--lang", lang])
    assert result.exit_code == 1
    reason = t("errors.import.unsafe_member.reason.link", lang)
    expected = t("errors.import.unsafe_member", lang, member=f"{root}/x", reason=reason)
    output = " ".join(result.output.split())
    assert " ".join(expected.split()) in output
    assert output.count(reason) == 1  # not repeated on a reason line
    if lang != "en":  # (English output also shows the technical message, which names the code)
        assert "link" not in output


def test_parse_size() -> None:
    assert parse_size("20G") == 20 * 1024**3
    assert parse_size("512MB") == 512 * 1024**2
    assert parse_size("1.5GiB") == int(1.5 * 1024**3)
    assert parse_size("1048576") == 1048576
    for bad in ("", "lots", "-1G", "0"):
        with pytest.raises(CliError):
            parse_size(bad)


# ============================================================================================
# migrate
# ============================================================================================


def _note_step(root: Path) -> None:
    (root / "direction").mkdir(exist_ok=True)
    (root / "direction" / "format-2.md").write_text("added by the v1 → v2 step\n", encoding="utf-8")


@pytest.fixture
def v1_ws(tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    ws = init_workspace(tmp_path / "old", name="Old", git=False)
    PointService(ws).add_user_point("An idea from the old format", actor=USER)
    ws.close()
    monkeypatch.setattr(config_mod, "SUPPORTED_SCHEMA_VERSION", 2)
    monkeypatch.setattr(workspace_mod, "SUPPORTED_SCHEMA_VERSION", 2)
    monkeypatch.setattr(
        "orange_core.migrations.MIGRATIONS", (Migration(1, "add a format-2 note", _note_step),)
    )
    monkeypatch.chdir(ws.root)
    return ws.root


@pytest.mark.parametrize("lang", LOCALES)
def test_migrate_dry_run_then_for_real(v1_ws: Path, lang: str) -> None:
    result = run_cli(["migrate", "--dry-run", "--lang", lang])
    assert result.exit_code == 0, result.output
    out = result.output
    assert t("cli.migrate.version", lang, version=1, supported=2) in out
    assert t("cli.migrate.step", lang, old=1, new=2, description="add a format-2 note") in out
    assert t("cli.migrate.dry_run_ok", lang) in out
    assert read_toml(v1_ws / "orange.toml")["schema_version"] == 1
    assert not (v1_ws / "direction" / "format-2.md").exists()

    result = run_cli(["migrate", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert t("cli.migrate.done", lang, version=2) in result.output
    backups = list((v1_ws / ".orange-cache" / "backups").glob("*.zip"))
    assert len(backups) == 1
    assert t("cli.migrate.backup", lang, path=str(backups[0])) in result.output
    assert read_toml(v1_ws / "orange.toml")["schema_version"] == 2
    assert (v1_ws / "direction" / "format-2.md").is_file()
    again = run_cli(["migrate", "--lang", lang])
    assert t("cli.migrate.status.current", lang) in again.output


def test_migrate_all(v1_ws: Path, tmp_path: Path) -> None:
    gone = init_workspace(tmp_path / "gone", name="Gone", git=False)
    gone.close()
    newer = init_workspace(tmp_path / "newer", name="Newer", git=False)
    newer.close()
    toml = newer.root / "orange.toml"
    toml.write_text(toml.read_text(encoding="utf-8").replace("schema_version = 1", "schema_version = 7"))
    import shutil

    shutil.rmtree(gone.root)
    result = run_cli(["--json", "migrate", "--all", "--dry-run"])
    assert result.exit_code == 1  # one workspace was written by a newer Orange
    items = {item["name"]: item for item in json.loads(result.stdout)["workspaces"]}
    assert items["Old"]["status"] == "older" and items["Old"]["dry_run"] is True
    assert items["Gone"]["status"] == "missing"
    assert items["Newer"]["status"] == "newer"
    assert read_toml(v1_ws / "orange.toml")["schema_version"] == 1  # dry run

    shutil.rmtree(newer.root)
    result = run_cli(["migrate", "--all", "--lang", "zh-CN"])
    assert result.exit_code == 0, result.output  # a missing folder is reported, not a failure
    assert t("cli.migrate.all_migrated", "zh-CN", old=1, new=2) in result.output
    assert t("cli.migrate.all_status.missing", "zh-CN") in result.output
    assert read_toml(v1_ws / "orange.toml")["schema_version"] == 2


def test_migrate_reports_changed_builtin_overrides(
    tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After an upgrade, migrate lists the copied builtins whose builtin changed (plan §5.8)."""
    from orange_core import resources
    from orange_core.skills import override_builtin

    content = tmp_path / "content"
    (content / "skills").mkdir(parents=True)
    (content / "locales").symlink_to(resources.locales_root(), target_is_directory=True)
    builtin = content / "skills" / "review"
    builtin.mkdir()
    skill_md = builtin / "SKILL.md"
    skill_md.write_text("---\nname: review\ndescription: builtin review\n---\nBody.\n", encoding="utf-8")
    monkeypatch.setenv(resources.ENV_CONTENT_ROOT, str(content))
    resources.clear_cache()
    try:
        override_builtin("review", "user")
        skill_md.write_text(skill_md.read_text(encoding="utf-8") + "\nUpstream change.\n", encoding="utf-8")
        ws = make_workspace(tmp_path / "ws")
        monkeypatch.chdir(ws)

        result = run_cli(["migrate"])
        assert result.exit_code == 0, result.output
        assert t("cli.migrate.skill_overrides", "en", count=1) in result.output
        assert "orange skill diff review --scope user" in result.output
        assert "orange skill keep review --scope user" in result.output

        data = json.loads(run_cli(["--json", "migrate"]).stdout)
        assert any(s["name"] == "review" and s["builtin_changed"] for s in data["skill_overrides"])

        dry = json.loads(run_cli(["--json", "migrate", "--dry-run"]).stdout)
        assert "skill_overrides" not in dry  # the key is omitted entirely on a dry run
    finally:
        resources.clear_cache()


def test_migrate_lists_removed_builtin_separately(
    tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A removed builtin is an informational note, not a "needs review" warning, and gets no override."""
    import shutil

    from orange_core import resources
    from orange_core.skills import override_builtin

    content = tmp_path / "content"
    (content / "skills").mkdir(parents=True)
    (content / "locales").symlink_to(resources.locales_root(), target_is_directory=True)
    builtin = content / "skills" / "gone"
    builtin.mkdir()
    (builtin / "SKILL.md").write_text("---\nname: gone\ndescription: builtin gone\n---\nBody.\n", encoding="utf-8")
    monkeypatch.setenv(resources.ENV_CONTENT_ROOT, str(content))
    resources.clear_cache()
    try:
        override_builtin("gone", "user")
        shutil.rmtree(builtin)  # the builtin no longer ships
        ws = make_workspace(tmp_path / "ws")
        monkeypatch.chdir(ws)

        result = run_cli(["migrate"])
        assert result.exit_code == 0, result.output
        assert t("cli.migrate.skill_removed_heading", "en", count=1) in result.output
        assert t("cli.skill.removed_note", "en") in result.output
        assert "orange skill override gone --overwrite" not in result.output
        assert t("cli.layer.user", "en") in result.output  # localized layer label
        # a removed copy alone is not "needs review"
        assert t("cli.migrate.skill_overrides", "en", count=1) not in result.output
    finally:
        resources.clear_cache()


# ============================================================================================
# cache / history / rollback (through the server)
# ============================================================================================


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = make_workspace(tmp_path / "ws")
    monkeypatch.chdir(root)
    return root


@pytest.fixture
def server(orange_home: Path, ws: Path) -> Iterator[FakeServer]:
    with FakeServer(orange_home) as fake:
        fake.json("POST", "/workspaces", {"id": fake.ws, "name": "Demo project", "path": str(ws)})
        yield fake


@pytest.mark.parametrize("lang", LOCALES)
def test_cache_show_and_move(server: FakeServer, ws: Path, orange_home: Path, lang: str) -> None:
    server.json(
        "GET",
        server.wpath("/cache"),
        {
            "location": "workspace",
            "path": str(ws / ".orange-cache"),
            "size_bytes": 2048,
            "storage_warnings": ["storage.external_drive"],
        },
    )
    result = run_cli(["cache", "show", "--lang", lang])
    assert result.exit_code == 0, result.output
    out = result.output
    assert t("cli.cache.location.workspace", lang, path=str(ws / ".orange-cache")) in out
    assert t("workspace.storage.external_drive", lang) in out
    assert t("cli.cache.hint_move", lang) in out

    home_cache = orange_home / "workspaces" / server.ws
    move = server.json(
        "POST",
        server.wpath("/cache/move"),
        {"workspace_id": server.ws, "from": str(ws / ".orange-cache"), "to": str(home_cache), "bytes": 2048,
         "files": 3, "location": "home", "cache": {"location": "home", "path": str(home_cache)}},
    )  # fmt: skip
    result = run_cli(["cache", "move", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert json.loads(move.calls[-1].request.content) == {"to": "home"}
    assert t("cli.cache.moved.home", lang, path=str(home_cache), size="2.0 KB") in result.output
    run_cli(["cache", "move", "--back"])
    assert json.loads(move.calls[-1].request.content) == {"to": "workspace"}


@pytest.mark.parametrize("lang", LOCALES)
def test_cache_show_and_move_say_where_other_chats_are(
    server: FakeServer, ws: Path, orange_home: Path, lang: str
) -> None:
    cache, home = str(ws / ".orange-cache"), str(orange_home / "workspaces" / server.ws)
    places = [
        ({"path": home, "used_by": "/a/copy", "opens": True}, "open"),
        ({"path": home, "used_by": "/a/copy", "opens": False}, "used_by"),
        ({"path": home, "used_by": None, "opens": False}, "elsewhere"),
    ]
    hint = t("cli.cache.other.hint", lang, cache=cache)
    for place, key in places:
        info = {"location": "workspace", "path": cache, "other_chats": [place]}
        server.json("GET", server.wpath("/cache"), info)
        moved = {"from": home, "to": cache, "bytes": 1, "cache": info}
        server.json("POST", server.wpath("/cache/move"), moved)
        for command in (["cache", "show"], ["cache", "move", "--back"]):
            out = run_cli([*command, "--lang", lang]).output
            assert t(f"cli.cache.other.{key}", lang, path=home, folder="/a/copy") in out
            assert (hint in out) == (key != "open")


def test_cache_move_refused_while_jobs_run(server: FakeServer) -> None:
    server.error(
        "POST", server.wpath("/cache/move"), "workspace.jobs_active", 409, jobs=["J0002"], ids="J0002"
    )
    result = run_cli(["cache", "move", "--lang", "zh-CN"])
    assert result.exit_code == 1
    assert t("errors.workspace.jobs_active", "zh-CN", ids="J0002") in result.output


HISTORY = {
    "status": "ok",
    "has_more": True,
    "hide_git": True,
    "auto_commit": True,
    "last_rollback": None,
    "items": [
        {"commit": "f" * 40, "short": "fffffff", "at": "2026-12-03T10:15:00+08:00", "subject": "x",
         "author_name": "Orange", "by_orange": True,
         "reasons": [{"kind": "job", "subject": "J0003", "value": "completed"}, {"kind": "point", "subject": "P0007"}]},
        {"commit": COMMIT, "short": "0123456", "at": "2026-12-02T09:00:00+08:00", "subject": "Fix a typo",
         "author_name": "Me", "by_orange": False, "reasons": []},
    ],
}  # fmt: skip


@pytest.mark.parametrize("lang", LOCALES)
def test_history_lists_versions(server: FakeServer, lang: str) -> None:
    route = server.json("GET", server.wpath("/history"), HISTORY)
    result = run_cli(["history", "-n", "2", "--lang", lang])
    assert result.exit_code == 0, result.output
    out = result.output
    first = "; ".join(
        [
            t("cli.history.reason.job", lang, subject="J0003", value=t("cli.job.state.completed", lang)),
            t("cli.history.reason.point", lang, subject="P0007"),
        ]
    )
    assert t("cli.history.item", lang, version="fffffff", at="2026-12-03 10:15", text=first) in out
    assert t("cli.history.item", lang, version="0123456", at="2026-12-02 09:00", text="Fix a typo") in out
    assert t("cli.history.more", lang, limit=2) in out
    assert t("cli.history.hint", lang) in out
    assert route.calls[-1].request.url.params["limit"] == "2"


def test_history_without_repository(server: FakeServer) -> None:
    server.json(
        "GET", server.wpath("/history"), {**HISTORY, "status": "no_repo", "items": [], "has_more": False}
    )
    result = run_cli(["history", "--lang", "zh-CN"])
    assert result.exit_code == 0
    assert t("cli.history.status.no_repo", "zh-CN") in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_history_translates_paper_job_and_run_states(server: FakeServer, lang: str) -> None:
    payload = {
        **HISTORY,
        "has_more": False,
        "items": [
            {
                "commit": "f" * 40,
                "short": "fffffff",
                "at": "2026-12-03T10:15:00+08:00",
                "subject": "x",
                "author_name": "Orange",
                "by_orange": True,
                "reasons": [
                    {"kind": "paper_status", "subject": "W0001", "value": "reviewing"},
                    {"kind": "job", "subject": "J0001", "value": "completed"},
                    {"kind": "run_marked", "subject": "R0001", "value": "for_paper"},
                ],
            }
        ],
    }
    server.json("GET", server.wpath("/history"), payload)
    result = run_cli(["history", "--lang", lang])
    assert result.exit_code == 0, result.output
    out = result.output
    assert t("papers.status.reviewing", lang) in out
    assert t("cli.job.state.completed", lang) in out
    assert t("compute.mark.for_paper", lang) in out
    if lang == "zh-CN":
        for raw in ("reviewing", "completed", "for_paper"):
            assert raw not in out


PREVIEW = {
    "commit": COMMIT,
    "short": "0123456",
    "at": "2026-12-02T09:00:00+08:00",
    "subject": "Fix a typo",
    "reasons": [],
    "current": False,
    "to_seq": 12,
    "schema_version": 1,
    "changed_files": [{"status": "remove", "path": "points/P0002-x/point.md"}],
    "changed_total": 1,
    "jobs_active": [],
    "blockers": [],
    "can_rollback": True,
}
RESULT = {
    "to_commit": COMMIT,
    "short": "0123456",
    "at": "2026-12-02T09:00:00+08:00",
    "to_seq": 12,
    "before_commit": "a" * 40,
    "before_short": "aaaaaaa",
    "after_commit": "b" * 40,
    "jobs_marked": ["J0001"],
    "changed_files": [],
    "changed_total": 1,
    "last_seq": 30,
}


@pytest.mark.parametrize("lang", LOCALES)
def test_rollback_asks_then_rolls_back(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/history/0123456"), PREVIEW)
    post = server.json("POST", server.wpath(f"/history/{COMMIT}/rollback"), RESULT)
    declined = run_cli(["rollback", "0123456", "--lang", lang], input="n\n")
    assert declined.exit_code == 1
    assert t("cli.rollback.aborted", lang) in declined.output
    assert not post.called

    result = run_cli(["rollback", "0123456", "--lang", lang], input="y\n")
    assert result.exit_code == 0, result.output
    out = result.output
    assert t("cli.rollback.preview", lang, version="0123456", at="2026-12-02 09:00", count=1) in out
    assert t("cli.rollback.file.remove", lang, path="points/P0002-x/point.md") in out
    assert t("cli.rollback.done", lang, version="0123456") in out
    assert t("cli.rollback.undo", lang, version="aaaaaaa") in out
    assert t("cli.rollback.jobs_marked", lang, count=1, ids="J0001") in out
    assert json.loads(post.calls[-1].request.content) == {"confirm": True}  # the full id was posted


def test_rollback_json_needs_yes_and_reports_blockers(server: FakeServer) -> None:
    server.json("GET", server.wpath("/history/0123456"), PREVIEW)
    post = server.json("POST", server.wpath(f"/history/{COMMIT}/rollback"), RESULT)
    result = run_cli(["--json", "rollback", "0123456"])
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"]["code"] == "cli.confirmation_required"
    result = run_cli(["--json", "rollback", "0123456", "--yes"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["rolled_back"] is True and data["before_commit"] == "a" * 40
    assert post.call_count == 1

    blocked = {
        **PREVIEW,
        "jobs_active": ["J0004"],
        "blockers": ["workspace.jobs_active"],
        "can_rollback": False,
    }
    server.json("GET", server.wpath("/history/0123456"), blocked)
    result = run_cli(["rollback", "0123456", "--yes", "--lang", "zh-CN"])
    assert result.exit_code == 1
    assert t("errors.workspace.jobs_active", "zh-CN", ids="J0004") in result.output
    assert post.call_count == 1

    server.json("GET", server.wpath("/history/0123456"), {**PREVIEW, "current": True})
    result = run_cli(["rollback", "0123456", "--yes"])
    assert result.exit_code == 0
    assert t("cli.rollback.current", "en", version="0123456") in result.output
