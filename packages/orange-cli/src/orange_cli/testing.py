"""Test helpers for the CLI and its SDK (no network: the server is mocked with respx).

Typical use::

    from orange_cli.testing import FakeServer, make_workspace, run_cli

    def test_x(tmp_path, orange_home, monkeypatch):
        ws = make_workspace(tmp_path / "ws")
        monkeypatch.chdir(ws)
        with FakeServer(orange_home) as server:
            server.json("GET", f"/workspaces/{server.ws}/points", {"items": []})
            result = run_cli(["point", "list"])
        assert result.exit_code == 0

This module ships in the orange-cli wheel, but ``respx`` is only the optional extra ``testing``
(``pip install "orange-cli[testing]"``): it is imported when a :class:`FakeServer` is created, so
importing this module (and :func:`run_cli`, :func:`make_workspace`, :func:`sse_frames`) works in a
plain installation.
"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
from orange_core.workspace import folder_workspace_id
from typer.testing import CliRunner

from orange_cli.sdk import API_VERSION

if TYPE_CHECKING:
    import respx

__all__ = [
    "BASE_URL",
    "PORT",
    "TOKEN",
    "WORKSPACE_ID",
    "FakeServer",
    "make_workspace",
    "run_cli",
    "sse_frames",
    "write_server_json",
]

PORT = 48765
BASE_URL = f"http://127.0.0.1:{PORT}"
TOKEN = "test-token-0123456789abcdef"
WORKSPACE_ID = "11111111-2222-4333-8444-555555555555"


def write_server_json(
    home: Path,
    *,
    pid: int | None = None,
    port: int | None = PORT,
    token: str = TOKEN,
    socket: str | None = None,
    **extra: Any,
) -> Path:
    """Write ``<home>/server.json`` (pid defaults to this process, which is alive)."""
    home.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {"pid": os.getpid() if pid is None else pid, "token": token, "version": "0.1.0"}
    if port is not None:
        data["port"] = port
    if socket is not None:
        data["socket"] = socket
    data.update(extra)
    path = home / "server.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    path.chmod(0o600)
    return path


def make_workspace(
    root: Path, *, name: str = "Demo project", locale: str = "en", workspace_id: str = WORKSPACE_ID
) -> Path:
    """A minimal workspace folder (``orange.toml`` only; nothing is registered)."""
    from orange_core.config import LocaleSection, ProjectConfig, ProjectSection, save_project_config

    root.mkdir(parents=True, exist_ok=True)
    config = ProjectConfig(
        project=ProjectSection(workspace_id=workspace_id, name=name),
        locale=LocaleSection(ui_locale=locale, agent_language=locale),  # type: ignore[arg-type]
    )
    save_project_config(root / "orange.toml", config)
    return root


def sse_frames(events: Sequence[dict[str, Any]], *, pings: bool = True) -> bytes:
    """Encode domain events as SSE frames (``id: <seq>``, ``event: <type>``, JSON data)."""
    out: list[str] = []
    if pings:
        out.append(": ping\n\n")
    for event in events:
        out.append(f"id: {event['seq']}\nevent: {event['type']}\ndata: {json.dumps(event)}\n\n")
    return "".join(out).encode("utf-8")


def judgement(*lines: tuple[str, list[str]], **fields: Any) -> dict[str, Any]:
    """A ``GET …/judgement`` answer that passes ``lines`` (text, point ids) on; without ratings."""
    passed_on = {
        "lines": [{"text": text, "ids": ids, "source": "archive"} for text, ids in lines],
        "count": sum(len(ids) for _, ids in lines),
        "left_out": 0,
    }
    excluded = {"not_blind": 0, "older_rubric": 0, "other_target": 0}
    table = {"target": None, "n": 0, "rows": [], "excluded": excluded}
    view = {"enabled": True, "passed_on": passed_on, "withheld": [], "imported": None, "ratings": [], "table": table}
    return {**view, **fields}


def next_rating(**fields: Any) -> dict[str, Any]:
    """A ``GET …/ratings/next`` answer; without ``fields``: nothing waits."""
    nothing = {
        "job_id": None, "done": 0, "size": 0, "pid": None, "digest": None, "ticket": None, "card": None,
        "score_seen": None, "seen_on": None,
    }  # fmt: skip
    return {**nothing, **fields}


class FakeServer:
    """A respx-mocked Orange server at :data:`BASE_URL` plus a matching ``server.json``.

    ``GET /api/version`` answers the ``api_version`` of the CLI and ``POST /api/workspaces`` (the CLI opens the project's
    folder before it uses the id) answers with the id in the folder's ``orange.toml`` by default;
    ``GET …/judgement`` with nothing to pass on, ``GET …/ratings/next`` with nothing to rate. Register more routes with
    :meth:`json` / :meth:`route` (the same method and path replaces a default); unmatched requests fail the
    test (respx raises).
    """

    def __init__(self, home: Path, *, ws: str = WORKSPACE_ID, version: dict[str, Any] | None = None) -> None:
        try:
            import respx  # optional extra "testing": imported lazily (see the module docstring)
        except ImportError as exc:
            raise ImportError(
                'FakeServer needs respx: install the testing extra (pip install "orange-cli[testing]")'
            ) from exc

        self.home = home
        self.ws = ws
        self.router = respx.mock(base_url=BASE_URL + "/api", assert_all_called=False)
        self._version = version or {"name": "orange", "version": "0.1.0", "api_version": API_VERSION}

    def __enter__(self) -> FakeServer:
        write_server_json(self.home)
        self.router.__enter__()
        self.version_route = self.router.get("/version").mock(
            return_value=httpx.Response(200, json=self._version)
        )
        self.open_route = self.route("POST", "/workspaces").mock(side_effect=self._open)
        self.json("GET", self.wpath("/judgement"), judgement())
        self.json("GET", self.wpath("/ratings/next"), next_rating())
        return self

    def _open(self, request: httpx.Request) -> httpx.Response:
        path = json.loads(request.content)["path"]
        return httpx.Response(200, json={"id": folder_workspace_id(path) or self.ws, "path": path})

    def __exit__(self, *exc: Any) -> None:
        self.router.__exit__(*exc)

    def json(self, method: str, path: str, body: Any = None, status: int = 200, **kwargs: Any) -> respx.Route:
        """Answer ``method /api<path>`` with a JSON body (``None`` + 204 → empty)."""
        response = (
            httpx.Response(status) if body is None and status == 204 else httpx.Response(status, json=body)
        )
        return self.router.route(method=method, path=path, **kwargs).mock(return_value=response)

    def error(
        self, method: str, path: str, code: str, status: int, message: str = "", **details: Any
    ) -> respx.Route:
        body = {"error": {"code": code, "message": message or code, "details": details}}
        return self.router.route(method=method, path=path).mock(
            return_value=httpx.Response(status, json=body)
        )

    def route(self, method: str, path: str, **kwargs: Any) -> respx.Route:
        return self.router.route(method=method, path=path, **kwargs)

    def wpath(self, suffix: str = "") -> str:
        """``/workspaces/<ws><suffix>``."""
        return f"/workspaces/{self.ws}{suffix}"


def run_cli(args: Sequence[str], *, input: str | None = None, env: dict[str, str] | None = None) -> Any:
    """Invoke the ``orange`` app in-process; returns the Typer ``Result``."""
    from orange_cli.main import app

    return CliRunner().invoke(app, list(args), input=input, env=env, catch_exceptions=False)
