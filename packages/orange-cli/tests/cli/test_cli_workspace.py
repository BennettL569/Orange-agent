"""``orange workspace list`` and ``orange workspace remove`` in en and zh-CN."""

from __future__ import annotations

import json
import shlex
import shutil
from pathlib import Path

import pytest
from orange_cli import sdk
from orange_cli.testing import FakeServer, run_cli
from orange_core.i18n import t
from orange_core.paths import home_paths
from orange_core.workspace import init_workspace

LOCALES = ["en", "zh-CN"]


@pytest.fixture(autouse=True)
def _no_spawn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sdk, "spawn_server", lambda home: pytest.fail("the CLI must not spawn a server here"))
    monkeypatch.delenv("ORANGE_LOCALE", raising=False)


@pytest.mark.parametrize("lang", LOCALES)
def test_workspace_list_empty_and_states(tmp_path: Path, orange_home: Path, lang: str) -> None:
    # empty registry (local, no server needed)
    empty = run_cli(["workspace", "list", "--lang", lang])
    assert empty.exit_code == 0, empty.output
    assert t("workspace.registry.empty", lang) in empty.output

    a = init_workspace(tmp_path / "alpha", name="Alpha", git=False)
    b = init_workspace(tmp_path / "beta", name="Beta", git=False)
    a.close()
    b.close()
    shutil.rmtree(b.root)
    cache_a = home_paths().workspace_cache(a.id)
    cache_a.mkdir(parents=True, exist_ok=True)

    listed = run_cli(["workspace", "list", "--lang", lang], env={"COLUMNS": "300"})
    assert listed.exit_code == 0, listed.output
    assert "Alpha" in listed.output and "Beta" in listed.output
    assert str(a.root) in listed.output and str(b.root) in listed.output
    assert a.id in listed.output and b.id in listed.output
    assert t("workspace.registry.missing", lang) in listed.output

    as_json = run_cli(["--json", "workspace", "list"])
    assert as_json.exit_code == 0, as_json.output
    payload = json.loads(as_json.stdout)
    by_id = {item["id"]: item for item in payload["items"]}
    assert set(by_id) == {a.id, b.id}
    assert by_id[a.id]["name"] == "Alpha"
    assert by_id[a.id]["path"] == str(a.root)
    assert by_id[a.id]["missing"] is False
    assert by_id[a.id]["last_opened"]
    assert by_id[a.id]["home_cache"] == str(cache_a)
    assert by_id[b.id]["missing"] is True
    assert by_id[b.id]["home_cache"] is None


@pytest.mark.parametrize("lang", LOCALES)
def test_workspace_remove_confirm_yes_json_missing_and_cache(
    tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    a = init_workspace(tmp_path / "alpha", name="Alpha", git=False)
    b = init_workspace(tmp_path / "beta two", name="Beta", git=False)
    a.close()
    b.close()
    shutil.rmtree(b.root)
    cache_a = home_paths().workspace_cache(a.id)
    cache_a.mkdir(parents=True, exist_ok=True)

    with FakeServer(orange_home) as server:
        del_a = server.json(
            "DELETE",
            f"/workspaces/{a.id}",
            {"id": a.id, "name": "Alpha", "path": str(a.root), "missing": False, "home_cache": str(cache_a)},
        )
        del_b = server.json(
            "DELETE",
            f"/workspaces/{b.id}",
            {"id": b.id, "name": "Beta", "path": str(b.root), "missing": True, "home_cache": None},
        )

        # --json without --yes is refused
        need_yes = run_cli(["--json", "workspace", "remove", "Alpha"])
        assert need_yes.exit_code == 1
        assert json.loads(need_yes.stdout)["error"]["code"] == "cli.confirmation_required"
        assert del_a.call_count == 0

        # interactive decline aborts without calling server
        declined = run_cli(["workspace", "remove", "Alpha", "--lang", lang], input="n\n")
        assert declined.exit_code == 1
        assert del_a.call_count == 0

        # interactive confirm removes via server and prints reopen + cache guidance
        confirmed = run_cli(["workspace", "remove", "Alpha", "--lang", lang], input="y\n")
        assert confirmed.exit_code == 0, confirmed.output
        assert del_a.call_count == 1
        assert "Alpha" in confirmed.output
        assert str(a.root) in confirmed.output
        assert str(cache_a) in confirmed.output
        assert "orange web --workspace" in confirmed.output

        # --yes with a deleted folder matched by path mentions missing/new place
        removed_missing = run_cli(["workspace", "remove", str(b.root), "--yes", "--lang", lang])
        assert removed_missing.exit_code == 0, removed_missing.output
        assert del_b.call_count == 1
        assert t("cli.workspace.remove.reopen_missing", lang, path=shlex.quote(str(b.root))) in removed_missing.output

        # --json --yes outputs the server payload
        as_json = run_cli(["--json", "workspace", "remove", a.id[:8], "--yes"])
        assert as_json.exit_code == 0, as_json.output
        assert json.loads(as_json.stdout) == {
            "id": a.id,
            "name": "Alpha",
            "path": str(a.root),
            "missing": False,
            "home_cache": str(cache_a),
        }


@pytest.mark.parametrize("lang", LOCALES)
def test_workspace_remove_refuses_ambiguous_name(tmp_path: Path, orange_home: Path, lang: str) -> None:
    a = init_workspace(tmp_path / "one", name="Same", git=False)
    b = init_workspace(tmp_path / "two", name="Same", git=False)
    a.close()
    b.close()

    res = run_cli(["workspace", "remove", "Same", "--yes", "--lang", lang])
    assert res.exit_code == 1
    assert str(a.root) in res.output and str(b.root) in res.output
    assert a.id in res.output and b.id in res.output

    as_json = run_cli(["--json", "workspace", "remove", "Same", "--yes"])
    assert as_json.exit_code == 1
    err = json.loads(as_json.stdout)["error"]
    assert err["code"] == "workspace.ambiguous"
    assert {m["id"] for m in err["details"]["matches"]} == {a.id, b.id}


@pytest.mark.parametrize("lang", LOCALES)
def test_workspace_remove_unknown_reference(tmp_path: Path, orange_home: Path, lang: str) -> None:
    res = run_cli(["workspace", "remove", "nosuch", "--yes", "--lang", lang])
    assert res.exit_code == 1
    assert t("errors.cli.workspace.not_listed", lang, ref="nosuch") in " ".join(res.output.split())

    as_json = run_cli(["--json", "workspace", "remove", "nosuch", "--yes"])
    assert as_json.exit_code == 1
    assert json.loads(as_json.stdout)["error"]["code"] == "cli.workspace.not_listed"


def test_workspace_remove_refuses_empty_and_blank_keeps_dot(
    tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F1: empty or blank REF inside a workspace must not remove the current folder; '.' still works."""
    ws = init_workspace(tmp_path / "curr", name="Curr", git=False)
    ws.close()
    monkeypatch.chdir(ws.root)

    with FakeServer(orange_home) as server:
        del_ws = server.json(
            "DELETE",
            f"/workspaces/{ws.id}",
            {"id": ws.id, "name": "Curr", "path": str(ws.root), "missing": False, "home_cache": None, "cancelled_jobs": []},
        )
        for blank in ("", "   "):
            res = run_cli(["--json", "workspace", "remove", blank, "--yes"])
            assert res.exit_code == 1, res.output
            assert json.loads(res.stdout)["error"]["code"] == "cli.workspace.not_listed"
        assert del_ws.call_count == 0

        dot = run_cli(["workspace", "remove", ".", "--yes", "--lang", "en"])
        assert dot.exit_code == 0, dot.output
        assert del_ws.call_count == 1


@pytest.mark.parametrize("lang", LOCALES)
def test_workspace_remove_missing_confirm_mentions_cancelling_jobs_and_prints_cancelled_and_sends_path(
    tmp_path: Path, orange_home: Path, lang: str
) -> None:
    """F3 + F4: missing-entry confirm text warns jobs will be cancelled; CLI sends ?path= and prints cancelled_jobs."""
    ws = init_workspace(tmp_path / "gone-cli", name="GoneCli", git=False)
    ws_path = str(ws.root)
    ws.close()
    shutil.rmtree(ws.root)

    with FakeServer(orange_home) as server:
        del_ws = server.json(
            "DELETE",
            f"/workspaces/{ws.id}",
            {
                "id": ws.id,
                "name": "GoneCli",
                "path": ws_path,
                "missing": True,
                "home_cache": None,
                "cancelled_jobs": ["J0001", "J0002"],
            },
        )
        # Interactive confirmation on missing entry mentions cancelling jobs
        res = run_cli(["workspace", "remove", ws.id, "--lang", lang], input="y\n")
        assert res.exit_code == 0, res.output
        assert del_ws.call_count == 1
        assert del_ws.calls[0].request.url.params.get("path") == ws_path
        expected_confirm = t("cli.workspace.remove.confirm_missing", lang, name="GoneCli", path=ws_path)
        assert expected_confirm != "cli.workspace.remove.confirm_missing"
        assert " ".join(expected_confirm.split()) in " ".join(res.output.split())
        assert "J0001" in res.output and "J0002" in res.output


def test_workspace_list_shows_last_opened_in_local_time_and_json_keeps_offset(
    tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """F7: human table converts UTC last_opened to local time; --json keeps ISO with offset."""
    import time

    ws = init_workspace(tmp_path / "tz-proj", name="TzProj", git=False)
    ws.close()
    reg_file = orange_home / "workspaces.json"
    data = json.loads(reg_file.read_text(encoding="utf-8"))
    data[ws.id]["last_opened"] = "2026-12-29T10:30:00+00:00"
    reg_file.write_text(json.dumps(data), encoding="utf-8")

    monkeypatch.setenv("TZ", "UTC-8")  # POSIX TZ: UTC+8 (8 hours ahead of UTC)
    if hasattr(time, "tzset"):
        time.tzset()
    try:
        listed = run_cli(["workspace", "list", "--lang", "en"], env={"COLUMNS": "300"})
        assert listed.exit_code == 0, listed.output
        assert "2026-12-29 18:30" in listed.output
        assert "2026-12-29 10:30" not in listed.output

        as_json = run_cli(["--json", "workspace", "list"])
        assert as_json.exit_code == 0, as_json.output
        payload = json.loads(as_json.stdout)
        assert payload["items"][0]["last_opened"] == "2026-12-29T10:30:00+00:00"
    finally:
        monkeypatch.undo()
        if hasattr(time, "tzset"):
            time.tzset()


def test_workspace_remove_ambiguous_prints_candidates_once_in_english(
    tmp_path: Path, orange_home: Path
) -> None:
    """F8: ambiguous workspace error prints each candidate path once in English and keeps --json shape."""
    a = init_workspace(tmp_path / "dup-one", name="Ambig", git=False)
    b = init_workspace(tmp_path / "dup-two", name="Ambig", git=False)
    a.close()
    b.close()

    res = run_cli(["workspace", "remove", "Ambig", "--yes", "--lang", "en"], env={"COLUMNS": "400"})
    assert res.exit_code == 1
    assert res.output.count(str(a.root)) == 1, res.output
    assert res.output.count(str(b.root)) == 1, res.output

    as_json = run_cli(["--json", "workspace", "remove", "Ambig", "--yes"])
    assert as_json.exit_code == 1
    err = json.loads(as_json.stdout)["error"]
    assert err["code"] == "workspace.ambiguous"
    assert err["details"]["query"] == "Ambig"
    assert {m["id"] for m in err["details"]["matches"]} == {a.id, b.id}


@pytest.mark.parametrize("lang", LOCALES)
def test_workspace_remove_folder_vanishes_during_confirm_does_not_confirm_cancel_jobs(
    tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    """G2 (CLI): if the folder disappears while the present-folder confirmation prompt is open,
    answering 'y' sends cancel_jobs=false (not true) so the server refuses instead of cancelling
    jobs unannounced; when the folder is already missing, the CLI sends cancel_jobs=true."""
    import typer

    ws = init_workspace(tmp_path / "vanish", name="Vanish", git=False)
    ws_path = str(ws.root)
    ws.close()

    prompts_seen: list[str] = []

    def confirm_and_vanish(question: str, default: bool = False) -> bool:
        prompts_seen.append(question)
        shutil.rmtree(ws.root)
        return True

    monkeypatch.setattr(typer, "confirm", confirm_and_vanish)

    with FakeServer(orange_home) as server:
        del_refused = server.json(
            "DELETE",
            f"/workspaces/{ws.id}",
            {
                "error": {
                    "code": "workspace.remove_would_cancel_jobs",
                    "message": "removing would cancel unfinished jobs (J0004)",
                    "details": {"jobs": ["J0004"], "ids": "J0004"},
                }
            },
            status=409,
        )
        res = run_cli(["workspace", "remove", ws.id, "--lang", lang])
        assert res.exit_code == 1, res.output
        assert len(prompts_seen) == 1
        assert prompts_seen[0] == t("cli.workspace.remove.confirm", lang, name="Vanish", path=ws_path)
        assert del_refused.call_count == 1
        assert del_refused.calls[0].request.url.params.get("cancel_jobs") != "true"
        expected_err = t("errors.workspace.remove_would_cancel_jobs", lang, ids="J0004")
        assert expected_err != "errors.workspace.remove_would_cancel_jobs"
        assert "J0004" in res.output

        # Now the folder IS already missing before running the command -> CLI sends cancel_jobs=true
        del_ok = server.json(
            "DELETE",
            f"/workspaces/{ws.id}",
            {
                "id": ws.id,
                "name": "Vanish",
                "path": ws_path,
                "missing": True,
                "home_cache": None,
                "cancelled_jobs": ["J0004"],
            },
        )
        res2 = run_cli(["workspace", "remove", ws.id, "--yes", "--lang", lang])
        assert res2.exit_code == 0, res2.output
        assert del_ok.call_count == 2
        assert del_ok.calls[-1].request.url.params.get("cancel_jobs") == "true"


def test_workspace_list_and_remove_with_unreadable_folder(
    tmp_path: Path, orange_home: Path
) -> None:
    """Finding G: chmod 000 on one registered folder must not break `orange workspace list` or
    `orange workspace remove`."""
    import os

    if os.geteuid() == 0:
        pytest.skip("root ignores chmod 000")

    ok_ws = init_workspace(tmp_path / "readable", name="Readable", git=False)
    locked_ws = init_workspace(tmp_path / "unreadable", name="Unreadable", git=False)
    ok_id = ok_ws.id
    locked_id, locked_root = locked_ws.id, locked_ws.root
    ok_ws.close()
    locked_ws.close()

    os.chmod(locked_root, 0)
    try:
        listed = run_cli(["--json", "workspace", "list"])
        assert listed.exit_code == 0, listed.output
        by_id = {item["id"]: item for item in json.loads(listed.stdout)["items"]}
        assert by_id[ok_id]["missing"] is False
        assert by_id[locked_id]["missing"] is True

        human = run_cli(["workspace", "list", "--lang", "en"], env={"COLUMNS": "300"})
        assert human.exit_code == 0, human.output
        assert "Readable" in human.output and "Unreadable" in human.output

        with FakeServer(orange_home) as server:
            del_route = server.json(
                "DELETE",
                f"/workspaces/{locked_id}",
                {
                    "id": locked_id,
                    "name": "Unreadable",
                    "path": str(locked_root),
                    "missing": True,
                    "home_cache": None,
                    "cancelled_jobs": [],
                },
            )
            removed = run_cli(["workspace", "remove", locked_id, "--yes", "--lang", "en"])
            assert removed.exit_code == 0, removed.output
            assert del_route.call_count == 1
            assert del_route.calls[0].request.url.params.get("cancel_jobs") == "true"
    finally:
        os.chmod(locked_root, 0o755)
