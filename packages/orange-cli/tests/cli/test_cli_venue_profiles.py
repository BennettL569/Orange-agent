"""``orange venue profile …`` against the real server app (requests are forwarded to it in process),
inside and outside a project."""

from __future__ import annotations

import json
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
import yaml
from fastapi.testclient import TestClient
from orange_cli import sdk
from orange_cli.main import app
from orange_cli.render import _venue_notes
from orange_cli.testing import BASE_URL, PORT, run_cli, write_server_json
from orange_core.testing import FakeRuntime
from orange_server.app import create_app
from orange_server.settings import ServerSettings
from typer.testing import CliRunner


@pytest.fixture(autouse=True)
def _no_spawn(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(sdk, "spawn_server", lambda home: pytest.fail("the CLI must not spawn a server here"))
    monkeypatch.delenv("ORANGE_LOCALE", raising=False)
    monkeypatch.delenv("ORANGE_RUNTIME", raising=False)
    monkeypatch.delenv("VISUAL", raising=False)
    kept_tmp = tmp_path / "tmp"
    kept_tmp.mkdir()
    monkeypatch.setenv("TMPDIR", str(kept_tmp))
    monkeypatch.setattr(tempfile, "tempdir", str(kept_tmp))


@pytest.fixture
def server(orange_home: Path, tmp_path: Path) -> Iterator[TestClient]:
    settings = ServerSettings(port=PORT, home=orange_home, web_root=tmp_path / "web", dbos_enabled=False)
    app = create_app(settings, runtime_factory=FakeRuntime, enable_jobs=False)
    app.state.orange.extras["kb_watch"] = False
    with TestClient(app, base_url=BASE_URL) as client:
        token = app.state.orange.auth.token

        def forward(request: httpx.Request) -> httpx.Response:
            headers = {"Authorization": f"Bearer {token}", "X-Orange-Client": "cli"}
            if "content-type" in request.headers:
                headers["content-type"] = request.headers["content-type"]
            answer = client.request(request.method, str(request.url), content=request.read(), headers=headers)
            return httpx.Response(
                answer.status_code,
                content=answer.content,
                headers={"content-type": answer.headers.get("content-type", "")},
            )

        write_server_json(orange_home)
        with respx.mock(assert_all_called=False) as router:
            router.route(url__startswith=BASE_URL).mock(side_effect=forward)
            yield client


@pytest.fixture
def outside(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: TestClient) -> Path:
    folder = tmp_path / "plain"
    folder.mkdir()
    monkeypatch.chdir(folder)
    return folder


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, server: TestClient) -> Path:
    root = tmp_path / "proj"
    token = server.app.state.orange.auth.token  # type: ignore[attr-defined]
    made = server.post(
        "/api/workspaces",
        json={"path": str(root), "init": True, "name": "Demo"},
        headers={"Authorization": f"Bearer {token}", "X-Orange-Client": "cli"},
    )
    assert made.status_code == 201, made.text
    monkeypatch.chdir(root)
    return root


def editor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: str) -> None:
    script = tmp_path / "editor.py"
    script.write_text(
        "import sys, pathlib\np = pathlib.Path(sys.argv[1])\nt = p.read_text()\n" + code + "\np.write_text(t)\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("EDITOR", f"{sys.executable} {script}")


def out(args: list[str], code: int = 0, **kw: Any) -> str:
    result = run_cli(args, **kw)
    assert result.exit_code == code, result.output
    return result.output


def as_json(args: list[str], code: int = 0) -> Any:
    result = run_cli(["--json", *args])
    assert result.exit_code == code, result.output
    return json.loads(result.stdout)


FILL = "t = t.replace(\"en: ''\", 'en: Things.')"


def test_round_trip_outside_a_project(
    outside: Path, orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    editor(tmp_path, monkeypatch, FILL)
    assert "venue/my-journal" in out(["venue", "profile", "new", "--name", "My Journal"])
    mine = orange_home / "venues" / "venue-my-journal.yaml"
    assert mine.is_file()
    assert "venue/my-journal" in out(["venue", "list"])
    shown = as_json(["venue", "show", "venue/my-journal"])
    assert shown["layer"] == "user" and shown["unconfirmed_fields"] == ["scope"]
    checked = as_json(["venue", "profile", "check"])
    assert checked["ok"] and checked["items"][0]["unconfirmed_fields"] == ["scope"]

    editor(tmp_path, monkeypatch, "t = t.replace('Things.', 'Other things.')")
    assert "venue-my-journal.yaml" in out(["venue", "profile", "edit", "venue/my-journal"])
    assert "Other things." in mine.read_text(encoding="utf-8")

    exported = tmp_path / "out.yaml"
    out(["venue", "profile", "export", "venue/my-journal", "-o", str(exported)])
    out(["venue", "profile", "export", "venue/my-journal", "-o", str(exported)], 1)
    assert yaml.safe_load(out(["venue", "profile", "export", "venue/my-journal"]))["id"] == "venue/my-journal"
    out(["venue", "profile", "import", str(exported)], 1)  # the id is taken
    out(["venue", "profile", "import", str(exported), "--id", "venue/second"])
    assert (orange_home / "venues" / "venue-second.yaml").is_file()
    assert as_json(["venue", "profile", "copy", "venue/second", "venue/third"])["summary"]["id"] == "venue/third"

    out(["--json", "venue", "profile", "delete", "venue/third"], 1)
    assert as_json(["venue", "profile", "delete", "venue/third", "--yes"])["deleted"]["id"] == "venue/third"
    assert not (orange_home / "venues" / "venue-third.yaml").exists()


def test_invalid_text_is_kept(
    outside: Path, orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    editor(tmp_path, monkeypatch, FILL)
    out(["venue", "profile", "new", "venue/mine", "--name", "Mine"])
    before = (orange_home / "venues" / "venue-mine.yaml").read_bytes()
    editor(tmp_path, monkeypatch, "t = t.replace('venue_type: journal', 'venue_type: nonsense')")
    result = run_cli(["venue", "profile", "edit", "venue/mine"])
    assert result.exit_code == 1 and "venue_type" in result.stderr
    kept = Path(result.stderr.rsplit("is kept in ", 1)[1].split()[0])
    assert "venue_type: nonsense" in kept.read_text(encoding="utf-8")
    kept.unlink()
    assert (orange_home / "venues" / "venue-mine.yaml").read_bytes() == before


def test_project_layer_replace_show_original_and_broken_files(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out(["venue", "profile", "new", "--from", "venue/neurips", "venue/neurips", "--no-edit"], 1)
    out(["venue", "profile", "new", "--from", "venue/neurips", "venue/neurips", "--no-edit", "--replace"])
    folder = project / ".orange" / "venues"
    assert (folder / "venue-neurips.yaml").is_file()
    assert as_json(["venue", "show", "neurips"])["layer"] == "workspace"
    assert as_json(["venue", "show", "neurips", "--layer", "builtin"])["layer"] == "builtin"
    (folder / "bad.yaml").write_text("id: [\n", encoding="utf-8")
    listed = as_json(["venue", "list"])
    assert [(b["file"], b["errors"][0]["code"]) for b in listed["broken"]] == [("bad.yaml", "yaml_syntax")]
    assert as_json(["venue", "profile", "check"], 1)["ok"] is False
    assert "bad.yaml" in out(["venue", "profile", "check", str(folder / "bad.yaml")], 1)
    out(["venue", "profile", "delete", "bad.yaml", "--yes"])
    assert not (folder / "bad.yaml").exists()
    out(["venue", "profile", "delete", "venue/neurips", "--yes"])
    assert as_json(["venue", "show", "neurips"])["layer"] == "builtin"
    out(["venue", "profile", "delete", "venue/neurips", "--yes"], 1)  # built in


def test_edit_export_import_and_copy_inside_a_project(
    project: Path, orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    editor(tmp_path, monkeypatch, FILL)
    out(["venue", "profile", "new", "venue/mine", "--name", "Mine"])
    mine = project / ".orange" / "venues" / "venue-mine.yaml"
    assert mine.is_file()
    editor(tmp_path, monkeypatch, "t = t.replace('Things.', 'Other things.')")
    out(["venue", "profile", "edit", "venue/mine"])
    assert "Other things." in mine.read_text(encoding="utf-8")
    exported = tmp_path / "mine.yaml"
    out(["venue", "profile", "export", "venue/mine", "-o", str(exported)])
    taken = as_json(["venue", "profile", "import", str(exported), "--id", "venue/two"])
    assert taken["summary"]["id"] == "venue/two" and taken["layer"] == "workspace"
    copied = as_json(["venue", "profile", "copy", "venue/mine", "venue/three", "--layer", "user"])
    assert copied["layer"] == "user" and (orange_home / "venues" / "venue-three.yaml").is_file()


def test_new_from_openalex_lists_several_candidates(outside: Path, server: TestClient) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        sources = [
            {"id": f"https://openalex.org/S{i}", "display_name": name}
            for i, name in ((1, "Journal of Things"), (2, "Journal of Other Things"))
        ]
        return httpx.Response(200, json={"results": sources if request.url.path == "/sources" else []})

    server.app.state.orange.extras["venues.http_transport"] = httpx.MockTransport(handler)  # type: ignore[attr-defined]
    text = out(["venue", "profile", "new", "--openalex", "Things", "--no-edit"], 2)
    assert "S1" in text and "S2" in text


def test_point_matrix_names_the_own_profile_and_its_missing_sources() -> None:
    fit = {
        "target_id": "venue/mine",
        "level": "meets",
        "gaps": [],
        "confidence": "low",
        "profile_layer": "workspace",
        "profile_version": "2026.12.1",
        "unconfirmed_fields": ["scope"],
    }
    point = {
        "venue_fit": [fit],
        "outdated_verdicts": ["venue/mine"],
        "outdated_reasons": {"venue/mine": "profile_changed"},
    }
    notes = "\n".join(line.plain for line in _venue_notes(point))
    assert "Profile: venue/mine 2026.12.1 (your profile: project)" in notes
    assert "? venue/mine: No source recorded (unconfirmed): scope" in notes
    assert "The venue profile changed after this verdict was made." in notes
    old = {"venue_fit": [{k: v for k, v in fit.items() if not k.startswith(("profile", "unconfirmed"))}]}
    assert _venue_notes(old) == []
    named = {"venue_fit": [fit | {"profile_name": "Grand Journal of Mine"}]}
    notes = "\n".join(line.plain for line in _venue_notes(named))
    assert "Profile: Grand Journal of Mine (venue/mine 2026.12.1; your profile: project)" in notes


UNQUOTED = "t += '\\nfield_provenance:\\n  scope: {own_statement: true, retrieved_at: 2026-12-01}\\n'"


def test_an_unquoted_date_is_saved(outside: Path, orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    editor(tmp_path, monkeypatch, FILL + "\n" + UNQUOTED)
    result = as_json(["venue", "profile", "new", "venue/mine", "--name", "Mine"])
    assert "scope" not in result["unconfirmed_fields"]
    assert (orange_home / "venues" / "venue-mine.yaml").is_file()


@pytest.mark.parametrize("how", ["crash", "abort"])
def test_the_text_is_kept_on_every_way_out(
    outside: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    from orange_cli.commands import common, venue_profiles

    if how == "crash":
        real = venue_profiles._call

        def call(state: Any, method: str, path: str, **kw: Any) -> Any:
            if method == "PUT":
                raise RuntimeError("boom")
            return real(state, method, path, **kw)

        monkeypatch.setattr(venue_profiles, "_call", call)
        editor(tmp_path, monkeypatch, FILL)
    else:
        monkeypatch.setattr(common, "is_interactive", lambda: True)
        editor(tmp_path, monkeypatch, "t = t.replace('venue_type: journal', 'venue_type: nonsense')")
    # the runner catches here: a crash must still have printed where the text is
    args = ["venue", "profile", "new", "venue/mine", "--name", "Mine"]
    result = CliRunner().invoke(app, args, input="")
    assert result.exit_code != 0
    kept = Path(result.stderr.rsplit("is kept in ", 1)[1].split()[0])
    assert "venue/mine" in kept.read_text(encoding="utf-8")
    kept.unlink()


def test_repairing_a_broken_replacement(project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out(["venue", "profile", "new", "--from", "venue/neurips", "venue/neurips", "--no-edit", "--replace"])
    path = project / ".orange" / "venues" / "venue-neurips.yaml"
    good = path.read_text(encoding="utf-8")
    path.write_text("id: [\n", encoding="utf-8")
    editor(tmp_path, monkeypatch, f"t = {good!r}")
    result = run_cli(["venue", "profile", "edit", "venue-neurips.yaml"])
    assert result.exit_code == 1
    Path(result.stderr.rsplit("is kept in ", 1)[1].split()[0]).unlink()
    out(["venue", "profile", "edit", "venue-neurips.yaml", "--replace"])
    assert path.read_text(encoding="utf-8") == good
    from orange_cli.commands import common

    path.write_text("id: [\n", encoding="utf-8")
    monkeypatch.setattr(common, "is_interactive", lambda: True)
    out(["venue", "profile", "edit", "venue-neurips.yaml"], input="y\n")
    assert path.read_text(encoding="utf-8") == good


def test_deleting_by_file_name_names_the_uses(project: Path, server: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    editor(tmp_path, monkeypatch, FILL)
    out(["venue", "profile", "new", "venue/mine", "--name", "Mine"])
    headers = {"Authorization": f"Bearer {server.app.state.orange.auth.token}", "X-Orange-Client": "cli"}
    ws = server.get("/api/workspaces", headers=headers).json()
    ws_id = (ws.get("items") if isinstance(ws, dict) else ws)[0]["id"]
    target = {"venues": {"targets": [{"id": "venue/mine", "priority": "primary"}]}}
    assert server.patch(f"/api/workspaces/{ws_id}/config", json=target, headers=headers).status_code == 200
    text = out(["venue", "profile", "delete", "venue-mine.yaml", "--yes"])
    assert "venue/mine" in text and "target" in text.lower()


def test_list_keeps_builtin_problems_next_to_a_broken_own_file(
    orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orange_core.venues.loader import VenueRegistry

    folder = orange_home / "venues"
    folder.mkdir(parents=True)
    (folder / "bad.yaml").write_text("id: [\n", encoding="utf-8")
    real = VenueRegistry._check_builtin

    def modified(self: Any, root: Path) -> Any:
        report, verified, refused, notes = real(self, root)
        return report, verified, refused, [*notes, f"{root / 'venues' / 'bad.yaml'}: built-in profile modified"]

    monkeypatch.setattr(VenueRegistry, "_check_builtin", modified)
    monkeypatch.chdir(tmp_path)
    result = run_cli(["venue", "list"])
    assert result.exit_code == 0, result.output
    assert result.stderr.count("built-in profile modified") == 1
    assert result.stderr.count("bad.yaml") == 2


def test_a_date_at_the_end_of_time_lists(outside: Path, orange_home: Path) -> None:
    folder = orange_home / "venues"
    folder.mkdir(parents=True)
    (folder / "x.yaml").write_text(
        "id: venue/x\nkind: venue\nprofile_version: '1'\nname: X\nvenue_type: journal\ndiscipline: cs\n"
        "default_confidence: low\nscope: {summary: S}\n"
        "field_provenance: {scope: {own_statement: true, retrieved_at: 9999-01-01}}\n",
        encoding="utf-8",
    )
    assert "venue/x" in out(["venue", "list"])


def test_copy_of_the_original_and_a_bad_id(project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    editor(tmp_path, monkeypatch, FILL)
    out(["venue", "profile", "new", "venue/neurips", "--name", "Mine", "--replace"])
    copied = as_json(["venue", "profile", "copy", "venue/neurips", "venue/two", "--from-layer", "builtin"])
    assert copied["profile"]["name"]["en"] != "Mine"
    for args in (["copy", "venue/neurips", "my-neurips"], ["new", "my-neurips"]):
        result = run_cli(["venue", "profile", *args])
        assert result.exit_code == 1 and "venue/name" in result.output, result.output
        assert "no API route" not in result.output


def test_import_errors_are_in_the_users_language(
    outside: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text(
        "id: venue/x\nkind: venue\nprofile_version: '1'\nname: X\nvenue_type: journal\ndiscipline: cs\n"
        "default_confidence: low\nscope: {summary: S}\nissn: nope\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ORANGE_LOCALE", "zh-CN")
    result = run_cli(["venue", "profile", "import", str(bad)])
    assert result.exit_code == 1 and "不是 ISSN" in result.output, result.output


def test_a_taken_id_says_what_replace_would_do(project: Path, tmp_path: Path) -> None:
    def told(args: list[str]) -> str:
        result = run_cli(["venue", "profile", *args])
        assert result.exit_code == 1, result.output
        return " ".join(result.stderr.split())

    copy = ["copy", "venue/neurips", "venue/neurips"]
    assert "--replace uses yours and keeps the original" in told(copy)
    out(["venue", "profile", *copy, "--replace"])
    exported = tmp_path / "mine.yaml"
    out(["venue", "profile", "export", "venue/neurips", "-o", str(exported)])
    for args in (copy, ["new", "--from", "venue/neurips", "venue/neurips", "--no-edit"], ["import", str(exported)]):
        text = told(args)
        assert "--replace overwrites your profile venue/neurips" in text, text
        assert "keeps the original" not in text
    # another layer of the user's own: theirs stays
    out(["venue", "profile", "copy", "venue/neurips", "venue/two", "--layer", "user"])
    assert "keeps the original" in told(["copy", "venue/neurips", "venue/two", "--layer", "project"])


def test_check_missing_file_calls_it_missing(outside: Path) -> None:
    for lang, expected, forbidden in (
        ("en", "missing", "UTF-8"),
        ("zh-CN", "不存在", "UTF-8"),
    ):
        result = run_cli(["venue", "profile", "check", "nofile.yaml", "--lang", lang])
        assert result.exit_code == 1
        assert expected in result.output.lower() if lang == "en" else expected in result.output
        assert forbidden not in result.output
    data = as_json(["venue", "profile", "check", "nofile.yaml"], 1)
    assert data["items"][0]["errors"][0]["code"] == "file_not_found"


def test_delete_confirmation_uses_translated_layer_name(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orange_cli.commands import common

    out(["venue", "profile", "copy", "venue/neurips", "venue/neurips", "--replace"])
    out(["venue", "profile", "copy", "venue/neurips", "venue/user-one", "--layer", "user"])
    monkeypatch.setattr(common, "is_interactive", lambda: True)
    res_proj = run_cli(["venue", "profile", "delete", "venue/neurips", "--lang", "zh-CN"], input="n\n")
    assert "删除 venue/neurips（项目）吗？" in res_proj.output
    assert "project" not in res_proj.output
    res_user = run_cli(["venue", "profile", "delete", "venue/user-one", "--lang", "zh-CN"], input="n\n")
    assert "删除 venue/user-one（用户）吗？" in res_user.output
    assert "user" not in res_user.output.replace("venue/user-one", "")


def test_kept_files_go_into_test_tmp_dir(outside: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import tempfile

    assert Path(tempfile.gettempdir()).is_relative_to(tmp_path)
    result = run_cli(["venue", "profile", "new", "--from", "venue/neurips", "venue/neurips", "--no-edit"])
    assert result.exit_code == 1
    kept = Path(result.stderr.rsplit("is kept in ", 1)[1].split()[0])
    assert kept.is_relative_to(tmp_path) and kept.is_file()


@pytest.mark.parametrize("lang", ["en", "zh-CN"])
def test_new_no_edit_needs_source_and_help_says_so(project: Path, lang: str) -> None:
    help_res = run_cli(["venue", "profile", "new", "--help", "--lang", lang])
    assert help_res.exit_code == 0 and "--from" in help_res.output and "--openalex" in help_res.output
    res = run_cli(["venue", "profile", "new", "--name", "Blank", "--no-edit", "--lang", lang])
    assert res.exit_code == 1
    assert "--from" in res.output and "--openalex" in res.output
    assert "scope.summary" not in res.output


@pytest.mark.parametrize("lang", ["en", "zh-CN"])
@pytest.mark.parametrize(
    ("source", "target", "expected_prefix"),
    [
        ("tier/ccf-a-ai-ml-conf", "venue/x", "tier/"),
        ("venue/neurips", "tier/x", "venue/"),
    ],
)
def test_copy_wrong_kind_explains_prefix_rule(
    project: Path, lang: str, source: str, target: str, expected_prefix: str
) -> None:
    res = run_cli(["venue", "profile", "copy", source, target, "--lang", lang])
    assert res.exit_code == 1
    assert expected_prefix in res.output
    assert "must start with the kind" not in res.output and "以类型开头" not in res.output


def test_check_does_not_print_raw_loader_warnings(project: Path, caplog: pytest.LogCaptureFixture) -> None:
    folder = project / ".orange" / "venues"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "broken.yaml").write_text("[:\n", encoding="utf-8")
    with caplog.at_level("WARNING", logger="orange_core.venues.loader"):
        res = run_cli(["venue", "profile", "check"])
    assert res.exit_code == 1
    assert "broken.yaml" in res.output
    assert "ignoring invalid venue profile" not in res.output
    assert "ignoring invalid venue profile" not in (res.stderr or "")
    assert not any("ignoring invalid venue profile" in rec.getMessage() for rec in caplog.records)

