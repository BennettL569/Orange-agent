"""orange_cli.sdk: server.json, transports, errors, SSE, ensure_server / stop_server."""

from __future__ import annotations

import json
import os
import socket
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from socketserver import ThreadingMixIn, UnixStreamServer
from typing import Any, ClassVar

import httpx
import pytest
import respx
from orange_cli import sdk
from orange_cli.sdk import (
    API_VERSION,
    OrangeApiError,
    OrangeClient,
    ServerIncompatible,
    ServerInfo,
    ServerUnavailable,
    check_compatible,
    ensure_server,
    error_from_response,
    parse_sse,
    read_server_info,
    stop_server,
)
from orange_cli.testing import BASE_URL, TOKEN, WORKSPACE_ID, FakeServer, sse_frames, write_server_json

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


# --------------------------------------------------------------------------------------------
# server.json
# --------------------------------------------------------------------------------------------


def test_read_server_info_missing_corrupt_and_valid(orange_home: Path) -> None:
    assert read_server_info(orange_home) is None
    (orange_home / "server.json").write_text("{not json", encoding="utf-8")
    assert read_server_info(orange_home) is None
    write_server_json(orange_home, port=1234, socket="/tmp/x.sock", extra_key="kept")
    info = read_server_info(orange_home)
    assert info is not None
    assert (info.port, info.token, info.socket) == (1234, TOKEN, "/tmp/x.sock")
    assert info.model_extra == {"extra_key": "kept"}
    assert TOKEN not in repr(info)


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("127.0.0.1", "http://127.0.0.1:9"),
        ("0.0.0.0", "http://127.0.0.1:9"),
        ("localhost", "http://127.0.0.1:9"),
        ("::", "http://[::1]:9"),
        ("::1", "http://[::1]:9"),
    ],
)
def test_tcp_base_url(host: str, expected: str) -> None:
    assert ServerInfo(port=9, host=host).tcp_base_url() == expected
    assert ServerInfo().tcp_base_url() is None


# --------------------------------------------------------------------------------------------
# errors
# --------------------------------------------------------------------------------------------


def test_error_from_envelope_detail_and_text() -> None:
    env = httpx.Response(
        409,
        json={"error": {"code": "point.invalid_transition", "message": "nope", "details": {"reason": "x"}}},
    )
    err = error_from_response(env)
    assert (err.code, err.message, err.details, err.status) == (
        "point.invalid_transition",
        "nope",
        {"reason": "x"},
        409,
    )
    assert not err.is_conflict
    conflict = error_from_response(
        httpx.Response(409, json={"error": {"code": "conflict", "message": "stale"}})
    )
    assert conflict.is_conflict
    fastapi = error_from_response(httpx.Response(422, json={"detail": [{"loc": ["body"], "msg": "bad"}]}))
    assert fastapi.code == "validation_failed" and fastapi.details["detail"][0]["msg"] == "bad"
    text = error_from_response(httpx.Response(502, text="Bad gateway"))
    assert (text.code, text.message) == ("http_502", "Bad gateway")
    # same code as the server's own 401 envelope, so `cli.hint.auth.required` applies to both
    assert error_from_response(httpx.Response(401)).code == "auth.required"


def test_auth_hint_matches_server_code(
    orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: the hint was keyed `unauthorized`, a code the server never sends."""
    from orange_cli.testing import make_workspace, run_cli
    from orange_core.i18n import t

    monkeypatch.setattr(sdk, "spawn_server", lambda home: pytest.fail("must not spawn"))
    monkeypatch.delenv("ORANGE_LOCALE", raising=False)
    monkeypatch.chdir(make_workspace(tmp_path / "ws"))
    for lang in ("en", "zh-CN"):
        assert t("cli.hint.auth.required", lang) != "cli.hint.auth.required"
        with FakeServer(orange_home) as server:
            server.error("GET", server.wpath("/questions"), "auth.required", 401)
            result = run_cli(["inbox", "--lang", lang])
        assert result.exit_code == 1
        assert t("cli.hint.auth.required", lang) in result.output


def test_check_compatible() -> None:
    check_compatible({"api_version": API_VERSION, "version": "0.1.0"})
    with pytest.raises(ServerIncompatible) as exc:
        check_compatible({"api_version": API_VERSION + 1, "version": "0.9.0"})
    assert exc.value.code == "cli.server_incompatible"
    assert exc.value.details == {"server_version": "0.9.0", "server_api": API_VERSION + 1, "client_api": API_VERSION}
    with pytest.raises(ServerIncompatible) as too_old:
        check_compatible({"api_version": API_VERSION, "version": "0.3.0", "min_client_version": "0.2.0"})
    assert too_old.value.code == "cli.client_too_old"


def test_server_and_cli_speak_the_same_version() -> None:
    import orange_server

    assert orange_server.API_VERSION == API_VERSION


@pytest.mark.parametrize("lang", ["en", "zh-CN"])
@pytest.mark.parametrize(
    ("older", "command"),
    [
        (1, ["point", "archive", "P0005", "--never-again"]),
        (1, ["point", "rate", "P0005", "--answer", "worth"]),
        (1, ["point", "judgement"]),
        (2, ["exp", "plan", "P0005"]),
        (2, ["exp", "edit", "P0005", "--file", "plan.yaml"]),
        (2, ["exp", "lock", "P0005", "--yes"]),
        (2, ["exp", "check", "P0005"]),
        (2, ["point", "evidence", "P0005", "--metric", "acc", "--better", "higher", "--method", "R0001", "--dry-run"]),
        (2, ["run", "import", "results"]),
        (3, ["paper", "format", "W0001"]),
        (3, ["paper", "format", "W0001", "--page-limit", "9"]),
        (3, ["paper", "format", "W0001", "--names", "omit"]),
        (3, ["paper", "accept-format", "W0001", "--gate", "names_printed", "--reason", "the final version"]),
        (3, ["figure", "redraw", "acc.pdf", "--width", "88"]),
        (3, ["template", "add", "results"]),
        (3, ["template", "list"]),
        (3, ["template", "update", "conf-2027", "--try"]),
        (3, ["template", "remove", "conf-2027", "--yes"]),
    ],
)
def test_a_server_from_before_the_update_is_named(
    orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str, older: int, command: list[str]
) -> None:
    """The new commands need what the old server does not have: no half-done confirmation, no traceback, no "not found"."""
    from orange_cli.testing import make_workspace, run_cli
    from orange_core.i18n import t

    project = make_workspace(tmp_path / "project")
    monkeypatch.chdir(project)
    (project / "results").mkdir()
    (project / "plan.yaml").write_text("hypothesis: h\n", encoding="utf-8")
    with FakeServer(orange_home, version={"api_version": older, "version": "0.1.0"}) as server:
        result = run_cli([*command, "--lang", lang])
        asked = {call.request.url.path for call in server.router.calls}
    assert result.exit_code == 3 and asked == {"/api/version"}
    assert t("cli.hint.cli.server_incompatible", lang) in result.output and "Traceback" not in result.output


# --------------------------------------------------------------------------------------------
# requests, headers, transports
# --------------------------------------------------------------------------------------------


def test_requests_carry_token_and_client_header(orange_home: Path) -> None:
    with FakeServer(orange_home) as server:
        route = server.json("GET", server.wpath("/points"), {"items": [{"id": "P0001"}]})
        client = OrangeClient(orange_home)
        assert client.list_points(WORKSPACE_ID, status=["verified", "queued"], archived=True) == [
            {"id": "P0001"}
        ]
        assert client.transport_kind == "tcp"
        request = route.calls.last.request
        assert request.headers["Authorization"] == f"Bearer {TOKEN}"
        assert request.headers["X-Orange-Client"] == "cli"
        assert request.url.params.get_list("status") == ["verified", "queued"]
        assert request.url.params["archived"] == "true"
        client.close()


def test_api_error_raised_with_envelope(orange_home: Path) -> None:
    with FakeServer(orange_home) as server:
        server.error("POST", server.wpath("/jobs"), "job.already_running", 409, "busy")
        with OrangeClient(orange_home) as client, pytest.raises(OrangeApiError) as exc:
            client.start_job(WORKSPACE_ID, "explore", {})
        assert (exc.value.code, exc.value.status) == ("job.already_running", 409)


def test_connect_error_becomes_server_unavailable(orange_home: Path) -> None:
    write_server_json(orange_home)
    with respx.mock(base_url=BASE_URL + "/api") as router:
        router.get("/version").mock(side_effect=httpx.ConnectError("refused"))
        with OrangeClient(orange_home) as client, pytest.raises(ServerUnavailable):
            client.version()
        router.get("/doctor").mock(side_effect=httpx.ReadTimeout("slow"))
        with OrangeClient(orange_home) as client, pytest.raises(ServerUnavailable) as exc:
            client.doctor()
        assert exc.value.code == "cli.timeout"


def test_no_server_json_is_unavailable(orange_home: Path) -> None:
    with pytest.raises(ServerUnavailable):
        OrangeClient(orange_home).version()


def test_unix_socket_selected_when_present(orange_home: Path) -> None:
    sock = orange_home / "server.sock"
    sock.write_text("", encoding="utf-8")  # existence is what selects the transport
    write_server_json(orange_home)
    client = OrangeClient(orange_home)
    http = client.http
    assert client.transport_kind == "uds"
    assert str(http.base_url) == "http://orange"
    assert client.socket_path == sock
    client.close()
    # prefer_socket=False or a missing socket → TCP
    assert OrangeClient(orange_home, prefer_socket=False).http.base_url == httpx.URL(BASE_URL)
    sock.unlink()
    tcp = OrangeClient(orange_home)
    tcp.http  # noqa: B018 - build the transport
    assert tcp.transport_kind == "tcp"


def test_unix_socket_failure_falls_back_to_tcp(orange_home: Path) -> None:
    (orange_home / "server.sock").write_text("", encoding="utf-8")
    write_server_json(orange_home)
    with respx.mock(assert_all_called=True) as router:
        router.get("http://orange/api/version").mock(side_effect=httpx.ConnectError("no listener"))
        tcp = router.get(BASE_URL + "/api/version").mock(
            return_value=httpx.Response(200, json={"api_version": API_VERSION})
        )
        client = OrangeClient(orange_home)
        assert client.version() == {"api_version": API_VERSION}
        assert client.transport_kind == "tcp"
        assert tcp.calls.last.request.headers["Authorization"] == f"Bearer {TOKEN}"


class _UnixHTTPServer(ThreadingMixIn, UnixStreamServer):
    daemon_threads = True


class _Handler(BaseHTTPRequestHandler):
    seen: ClassVar[list[dict[str, str]]] = []

    def address_string(self) -> str:  # unix sockets have no client address
        return "unix"

    def log_message(self, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        type(self).seen.append({"path": self.path, "auth": self.headers.get("Authorization", "")})
        body = json.dumps({"name": "orange", "version": "0.1.0", "api_version": API_VERSION}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="unix sockets only")
def test_real_unix_socket_round_trip(orange_home: Path) -> None:
    short_dir = tempfile.mkdtemp(prefix="or-", dir="/tmp")  # AF_UNIX paths are limited to ~104 bytes
    sock_path = os.path.join(short_dir, "s.sock")
    server = _UnixHTTPServer(sock_path, _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        write_server_json(orange_home, port=None, socket=sock_path)
        _Handler.seen.clear()
        with OrangeClient(orange_home) as client:
            assert client.version()["api_version"] == API_VERSION
            assert client.transport_kind == "uds"
        assert _Handler.seen == [{"path": "/api/version", "auth": f"Bearer {TOKEN}"}]
    finally:
        server.shutdown()
        server.server_close()
        os.unlink(sock_path)
        os.rmdir(short_dir)


# --------------------------------------------------------------------------------------------
# SSE
# --------------------------------------------------------------------------------------------


def test_parse_sse_spec_details() -> None:
    lines = [
        ": comment",
        "retry: 500",
        "id: 7",
        "event: job.progress",
        "data: line one",
        "data:line two",
        "",
        "data: no-type",
        "",
        "data: dangling",
    ]
    msgs = list(parse_sse(lines))
    assert [(m.event, m.data, m.id) for m in msgs] == [
        ("job.progress", "line one\nline two", "7"),
        ("message", "no-type", "7"),
    ]
    assert msgs[0].retry == 500


def test_stream_events_resumes_with_last_event_id(orange_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sdk, "_sleep", lambda _s: None)
    first = sse_frames(
        [
            {"seq": 5, "type": "point.created", "subject": "P0001", "data": {}},
            {"seq": 6, "type": "job.progress", "subject": "J0001", "data": {"progress": {"round": 1}}},
        ]
    )
    second = sse_frames(
        [
            {"seq": 6, "type": "job.progress", "subject": "J0001", "data": {}},  # replayed: dropped
            {"seq": 7, "type": "job.completed", "subject": "J0001", "data": {}},
        ]
    )
    with FakeServer(orange_home) as server:
        route = server.route("GET", server.wpath("/events")).mock(
            side_effect=[
                httpx.Response(200, headers={"content-type": "text/event-stream"}, content=first),
                httpx.Response(200, headers={"content-type": "text/event-stream"}, content=second),
            ]
        )
        with OrangeClient(orange_home) as client:
            stream = client.stream_events(WORKSPACE_ID, since=4)
            seqs = [next(stream)["seq"] for _ in range(3)]
            stream.close()
        assert seqs == [5, 6, 7]
        assert route.calls[0].request.headers["Last-Event-ID"] == "4"
        assert route.calls[0].request.url.params["since"] == "4"
        assert route.calls[1].request.headers["Last-Event-ID"] == "6"


def test_stream_events_gives_up_after_retries(orange_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sdk, "_sleep", lambda _s: None)
    with FakeServer(orange_home) as server:
        route = server.route("GET", server.wpath("/events")).mock(side_effect=httpx.ConnectError("down"))
        with OrangeClient(orange_home) as client, pytest.raises(ServerUnavailable):
            list(client.stream_events(WORKSPACE_ID, max_retries=2))
        assert route.call_count == 3


def _sse(events: list[dict[str, Any]]) -> httpx.Response:
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse_frames(events))


def test_stream_events_reconnects_with_the_restarted_servers_token(
    orange_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: after a server restart (new token in server.json) the resumed stream still sent
    the old token, got 401 and `--follow` aborted."""
    monkeypatch.setattr(sdk, "_sleep", lambda _s: None)
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers["Authorization"])
        if len(seen) == 1:
            write_server_json(orange_home, token="NEW-token")  # the server restarts after this
            return _sse([{"seq": 5, "type": "job.progress", "subject": "J0001", "data": {}}])
        if request.headers["Authorization"] != "Bearer NEW-token":
            return httpx.Response(401, json={"error": {"code": "auth.required", "message": "no"}})
        return _sse([{"seq": 6, "type": "job.completed", "subject": "J0001", "data": {}}])

    with FakeServer(orange_home) as server:
        server.route("GET", server.wpath("/events")).mock(side_effect=handler)
        with OrangeClient(orange_home) as client:
            stream = client.stream_events(WORKSPACE_ID, since=4)
            seqs = [next(stream)["seq"] for _ in range(2)]
            stream.close()
    assert seqs == [5, 6]
    assert seen == [f"Bearer {TOKEN}", "Bearer NEW-token"]


def test_401_is_retried_once_with_a_fresh_server_json(orange_home: Path) -> None:
    with FakeServer(orange_home) as server:
        client = OrangeClient(orange_home)  # reads the current token
        write_server_json(orange_home, token="NEW-token")  # the server was restarted meanwhile

        def handler(request: httpx.Request) -> httpx.Response:
            if request.headers["Authorization"] != "Bearer NEW-token":
                return httpx.Response(401, json={"error": {"code": "auth.required", "message": "no"}})
            return httpx.Response(200, json={"items": []})

        route = server.route("GET", "/workspaces").mock(side_effect=handler)
        stream_route = server.route("GET", server.wpath("/events")).mock(side_effect=handler)
        with client:
            assert client.list_workspaces() == []
            assert route.call_count == 2
            # a token that is still wrong after the refresh is reported (no endless retry)
            write_server_json(orange_home, token="OTHER")
            client.refresh_server_info()
            write_server_json(orange_home, token="OTHER")
            with pytest.raises(OrangeApiError) as exc:
                client.list_workspaces()
            assert exc.value.code == "auth.required" and route.call_count == 3
            # the event stream retries a 401 once with the fresh descriptor, then gives up
            write_server_json(orange_home, token="YET-ANOTHER")
            with pytest.raises(OrangeApiError):
                next(client.stream_events(WORKSPACE_ID))
            assert stream_route.call_count == 2


def test_canned_stream_fixture_parses() -> None:
    lines = (FIXTURES / "explore_follow.sse").read_text(encoding="utf-8").splitlines()
    events = [m.json() for m in parse_sse(lines)]
    assert [e["seq"] for e in events] == [41, 42, 43, 44, 45, 46, 47]


# --------------------------------------------------------------------------------------------
# ensure_server / stop_server
# --------------------------------------------------------------------------------------------


class _FakeProc:
    def __init__(self, code: int | None = None) -> None:
        self.code = code

    def poll(self) -> int | None:
        return self.code


@pytest.fixture
def fake_time(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [0.0]
    monkeypatch.setattr(sdk, "_monotonic", lambda: now[0])

    def sleep(seconds: float) -> None:
        now[0] += seconds

    monkeypatch.setattr(sdk, "_sleep", sleep)
    return now


def test_ensure_server_uses_live_server(orange_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sdk, "spawn_server", lambda home: pytest.fail("must not spawn"))
    with FakeServer(orange_home):
        client = ensure_server(orange_home)
        assert client.server_version == {"name": "orange", "version": "0.1.0", "api_version": API_VERSION}


def test_ensure_server_spawns_and_waits(
    orange_home: Path, monkeypatch: pytest.MonkeyPatch, fake_time: list[float]
) -> None:
    spawned: list[Path] = []
    announced: list[bool] = []

    def spawn(home: Path) -> _FakeProc:
        spawned.append(home)
        return _FakeProc(None)

    monkeypatch.setattr(sdk, "spawn_server", spawn)
    with respx.mock(base_url=BASE_URL + "/api") as router:
        calls = {"n": 0}

        def version(_request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            if calls["n"] < 3:
                raise httpx.ConnectError("starting")
            return httpx.Response(200, json={"api_version": API_VERSION, "version": "0.1.0"})

        router.get("/version").mock(side_effect=version)
        real_probe = sdk.probe_server

        def probe(home: Path | None = None, **kw: Any) -> OrangeClient | None:
            if spawned and not (orange_home / "server.json").exists():
                write_server_json(orange_home)  # the "server" writes its descriptor
            return real_probe(home, **kw)

        monkeypatch.setattr(sdk, "probe_server", probe)
        client = ensure_server(orange_home, on_spawn=lambda: announced.append(True))
    assert spawned == [orange_home] and announced == [True]
    assert client.server_version is not None
    assert fake_time[0] < 15


def test_ensure_server_dead_pid_spawns(
    orange_home: Path, monkeypatch: pytest.MonkeyPatch, fake_time: list[float]
) -> None:
    write_server_json(orange_home, pid=999_999_999)
    monkeypatch.setattr(sdk, "pid_alive", lambda pid: False)
    monkeypatch.setattr(sdk, "spawn_server", lambda home: _FakeProc(3))
    with pytest.raises(ServerUnavailable) as exc:
        ensure_server(orange_home)
    assert exc.value.code == "cli.server_start_failed"
    assert exc.value.details["exit_code"] == 3
    assert exc.value.details["log"].endswith("server-start.log")


def test_ensure_server_timeout(
    orange_home: Path, monkeypatch: pytest.MonkeyPatch, fake_time: list[float]
) -> None:
    monkeypatch.setattr(sdk, "spawn_server", lambda home: _FakeProc(0))  # launcher detached fine
    with pytest.raises(ServerUnavailable) as exc:
        ensure_server(orange_home, timeout=2)
    assert exc.value.code == "cli.server_start_timeout"
    assert 2 <= fake_time[0] < 3


def test_ensure_server_incompatible_never_spawns(orange_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sdk, "spawn_server", lambda home: pytest.fail("must not spawn"))
    with (
        FakeServer(orange_home, version={"api_version": API_VERSION + 1, "version": "9.0.0"}),
        pytest.raises(ServerIncompatible),
    ):
        ensure_server(orange_home)


def test_ensure_server_spawn_disabled(orange_home: Path) -> None:
    with pytest.raises(ServerUnavailable):
        ensure_server(orange_home, spawn=False)


def test_spawn_server_command(orange_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def popen(cmd: list[str], **kwargs: Any) -> _FakeProc:
        seen.update(cmd=cmd, **kwargs)
        return _FakeProc(None)

    monkeypatch.setattr(sdk.subprocess, "Popen", popen)
    sdk.spawn_server(orange_home)
    assert seen["cmd"] == [sys.executable, "-m", "orange_server", "--detach"]
    assert seen["env"]["ORANGE_HOME"] == str(orange_home)
    assert seen["stdin"] is sdk.subprocess.DEVNULL
    if os.name == "posix":
        assert seen["start_new_session"] is True
    assert (orange_home / "cache" / "server-start.log").exists()


def test_stop_server_paths(
    orange_home: Path, monkeypatch: pytest.MonkeyPatch, fake_time: list[float]
) -> None:
    assert stop_server(orange_home) == "not_running"
    alive = {"value": True}
    killed: list[tuple[int, int]] = []
    monkeypatch.setattr(sdk, "pid_alive", lambda pid: alive["value"])

    def kill(pid: int, sig: int) -> None:
        killed.append((pid, sig))
        alive["value"] = False

    monkeypatch.setattr(sdk.os, "kill", kill)
    with FakeServer(orange_home):
        assert stop_server(orange_home) == "stopped"
    assert killed == [(os.getpid(), sdk.signal.SIGTERM)]

    # a pid that is alive but no Orange server answers: left alone unless --force
    alive["value"] = True
    killed.clear()
    with respx.mock(base_url=BASE_URL + "/api") as router:
        router.get("/version").mock(side_effect=httpx.ConnectError("nobody"))
        assert stop_server(orange_home) == "unresponsive"
        assert killed == []
        assert stop_server(orange_home, force=True) == "stopped"
    # still alive after the timeout
    alive["value"] = True
    monkeypatch.setattr(sdk.os, "kill", lambda pid, sig: None)
    assert stop_server(orange_home, force=True, timeout=1) == "timeout"


def test_ensure_server_waits_for_a_server_that_won_the_start_race(
    orange_home: Path, monkeypatch: pytest.MonkeyPatch, fake_time: list[float]
) -> None:
    """Regression: two CLIs started together; the losing launcher exits 1 ("already running") long
    before the winner answers /api/version, and the CLI failed with cli.server_start_failed."""
    import filelock

    winner = filelock.FileLock(str(orange_home / "server.lock"))  # held by the booting server
    winner.acquire()
    monkeypatch.setattr(sdk, "spawn_server", lambda home: _FakeProc(1))
    real_probe = sdk.probe_server
    polls = {"n": 0}

    def probe(home: Path | None = None, **kw: Any) -> OrangeClient | None:
        polls["n"] += 1
        if polls["n"] == 6:  # the winner finally writes server.json and serves
            write_server_json(orange_home)
        return real_probe(home, **kw)

    monkeypatch.setattr(sdk, "probe_server", probe)
    try:
        with respx.mock(base_url=BASE_URL + "/api") as router:
            router.get("/version").mock(return_value=httpx.Response(200, json={"api_version": API_VERSION}))
            client = ensure_server(orange_home)
        assert client.server_version == {"api_version": API_VERSION}
        assert polls["n"] == 6 and fake_time[0] < 15
    finally:
        winner.release()
    (orange_home / "server.json").unlink()
    # nobody holds the lock and no live server.json: our launcher's failure is final
    with pytest.raises(ServerUnavailable) as exc:
        ensure_server(orange_home)
    assert exc.value.code == "cli.server_start_failed"


def test_concurrent_clis_spawn_only_one_server(orange_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A CLI that finds another CLI spawning (spawn.lock held) waits, then uses that server."""
    import filelock

    monkeypatch.setattr(sdk, "spawn_server", lambda home: pytest.fail("the second CLI must not spawn"))
    other_cli = filelock.FileLock(str(orange_home / "cache" / "spawn.lock"))
    (orange_home / "cache").mkdir(parents=True, exist_ok=True)
    other_cli.acquire()
    up = threading.Event()
    result: dict[str, Any] = {}
    with respx.mock(base_url=BASE_URL + "/api") as router:

        def version(_request: httpx.Request) -> httpx.Response:
            if not up.is_set():
                raise httpx.ConnectError("not yet")
            return httpx.Response(200, json={"api_version": API_VERSION})

        router.get("/version").mock(side_effect=version)
        write_server_json(orange_home)

        def run() -> None:
            try:
                result["client"] = ensure_server(orange_home, timeout=5)
            except Exception as exc:  # pragma: no cover - reported below
                result["error"] = exc

        thread = threading.Thread(target=run)
        thread.start()
        thread.join(0.3)
        assert thread.is_alive()  # blocked on the other CLI's spawn lock
        up.set()  # the other CLI's server is ready …
        other_cli.release()  # … and it releases the lock
        thread.join(5)
    assert not thread.is_alive()
    assert "error" not in result and result["client"].server_version == {"api_version": API_VERSION}


def test_testing_helpers_import_without_respx() -> None:
    """orange_cli.testing ships in the wheel, where respx (a dev dependency) is not installed."""
    import subprocess

    code = "import sys; sys.modules['respx'] = None; import orange_cli.testing as t; print(t.TOKEN)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == TOKEN
    # only the respx-backed FakeServer needs the extra, and says how to get it
    code = (
        "import sys, pathlib; sys.modules['respx'] = None; from orange_cli.testing import FakeServer\n"
        "try:\n    FakeServer(pathlib.Path('.'))\nexcept ImportError as exc:\n    print(exc)"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert "orange-cli[testing]" in out.stdout


def test_ensure_server_lost_start_race_uses_winner(
    orange_home: Path, monkeypatch: pytest.MonkeyPatch, fake_time: list[float]
) -> None:
    """Our launcher fails (another CLI started the server first): use the running server."""

    def spawn(home: Path) -> _FakeProc:
        write_server_json(orange_home)  # the winner's descriptor
        return _FakeProc(1)

    monkeypatch.setattr(sdk, "spawn_server", spawn)
    with respx.mock(base_url=BASE_URL + "/api") as router:
        router.get("/version").mock(return_value=httpx.Response(200, json={"api_version": API_VERSION}))
        client = ensure_server(orange_home)
    assert client.server_version == {"api_version": API_VERSION}


def test_remove_workspace_uses_maintenance_timeout(orange_home: Path) -> None:
    """Finding C: DELETE /workspaces/{ws} can wait up to 60s for KB indexing to stop, so the SDK
    must send it with _MAINTENANCE_TIMEOUT instead of the 30s default."""
    with FakeServer(orange_home) as server:
        route = server.json(
            "DELETE",
            f"/workspaces/{WORKSPACE_ID}",
            {
                "id": WORKSPACE_ID,
                "name": "Alpha",
                "path": "/tmp/alpha",
                "missing": False,
                "home_cache": None,
                "cancelled_jobs": [],
            },
        )
        with OrangeClient(orange_home) as client:
            client.remove_workspace(WORKSPACE_ID, path="/tmp/alpha", cancel_jobs=False)
        timeout = route.calls[-1].request.extensions["timeout"]
        assert timeout == sdk._MAINTENANCE_TIMEOUT.as_dict()
