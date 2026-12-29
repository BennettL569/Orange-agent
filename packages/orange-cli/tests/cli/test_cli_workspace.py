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
