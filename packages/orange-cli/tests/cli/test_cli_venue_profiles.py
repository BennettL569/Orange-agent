"""``orange venue profile …`` against the real server app (requests are forwarded to it in process),
inside and outside a project."""

from __future__ import annotations

import json
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
import yaml
from fastapi.testclient import TestClient
from orange_cli import sdk
from orange_cli.render import _venue_notes
from orange_cli.testing import BASE_URL, PORT, run_cli, write_server_json
from orange_core.testing import FakeRuntime
from orange_server.app import create_app
from orange_server.settings import ServerSettings


@pytest.fixture(autouse=True)
def _no_spawn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sdk, "spawn_server", lambda home: pytest.fail("the CLI must not spawn a server here"))
    monkeypatch.delenv("ORANGE_LOCALE", raising=False)
    monkeypatch.delenv("VISUAL", raising=False)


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
