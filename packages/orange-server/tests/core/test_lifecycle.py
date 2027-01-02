"""Server lifecycle: real uvicorn on a free port + unix socket, server.json, instance lock, CLI."""

from __future__ import annotations

import json
import logging
import os
import socket
import stat
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from orange_core.testing import FakeRuntime
from orange_server import API_VERSION
from orange_server.__main__ import main
from orange_server.errors import ServerAlreadyRunning
from orange_server.lifecycle import (
    MAX_UNIX_PATH,
    AccessLogFilter,
    OrangeServer,
    ServerThread,
    bind_unix,
    instance_running,
    last_port_path,
    log_config,
    read_server_json,
    server_json_path,
    server_status,
    stop_server,
    unix_sockets_supported,
    write_server_json,
)
from orange_server.settings import ServerSettings


@pytest.fixture
def live_settings(orange_home: Path, tmp_path: Path) -> ServerSettings:
    return ServerSettings(port=0, home=orange_home, web_root=tmp_path / "web", dbos_enabled=False)


def _mode(path: Path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


def test_real_server_tcp_unix_socket_and_server_json(
    live_settings: ServerSettings, orange_home: Path
) -> None:
    fake = FakeRuntime()
    with ServerThread(live_settings, enable_jobs=False, runtime_factory=lambda: fake) as srv:
        info = read_server_json(orange_home)
        assert info is not None
        assert _mode(server_json_path(orange_home)) == 0o600
        assert info["pid"] == os.getpid()
        assert info["api_version"] == API_VERSION
        assert info["port"] > 0 and info["url"] == f"http://127.0.0.1:{info['port']}" == srv.url
        token = info["token"]
        assert len(token) >= 40

        # TCP (no auth needed for /version; bearer for the rest)
        assert httpx.get(f"{srv.url}/api/version", timeout=5).json()["api_version"] == API_VERSION
        assert httpx.get(f"{srv.url}/api/workspaces", timeout=5).status_code == 401
        auth = {"Authorization": f"Bearer {token}"}
        assert httpx.get(f"{srv.url}/api/workspaces", headers=auth, timeout=5).status_code == 200
        # the socket host name is refused over TCP
        assert httpx.get(f"{srv.url}/api/version", headers={"Host": "orange"}, timeout=5).status_code == 403

        # unix socket with Host: orange
        if unix_sockets_supported():
            sock = Path(info["socket"])
            assert stat.S_ISSOCK(os.stat(sock).st_mode)
            assert _mode(sock) == 0o600
            transport = httpx.HTTPTransport(uds=str(sock))
            with httpx.Client(transport=transport, base_url="http://orange", timeout=5) as uds:
                assert uds.get("/api/workspaces", headers=auth).status_code == 200
                assert uds.get("/api/workspaces").status_code == 401
                assert (
                    uds.post("/api/auth/code", headers={**auth, "X-Orange-Client": "cli"}).status_code == 200
                )
                assert uds.get("/api/version", headers={"Host": "evil.test"}).status_code == 403

        # one instance per user
        assert instance_running(orange_home)
        with pytest.raises(ServerAlreadyRunning) as exc_info:
            OrangeServer(live_settings, enable_jobs=False).prepare()
        assert exc_info.value.details["url"] == srv.url
        status = server_status(orange_home)
        assert status["running"] is True and status["reachable"] is True
        assert "token" not in status
        socket_file = Path(info["socket"]) if info.get("socket") else None

    # shutdown cleans up
    assert read_server_json(orange_home) is None
    assert not instance_running(orange_home)
    if socket_file is not None:
        assert not socket_file.exists()


def test_a_restart_keeps_the_address(live_settings: ServerSettings, orange_home: Path) -> None:
    """A page that is still open in the browser finds the server again."""

    def port() -> int:
        with ServerThread(live_settings, enable_jobs=False, runtime_factory=FakeRuntime) as srv:
            return srv.server.port

    first = port()
    assert port() == first
    for address in ("127.0.0.1", "0.0.0.0"):  # somebody else has it now: on this address, or on all of them
        with socket.socket() as other:
            other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            other.bind((address, first))
            other.listen()
            assert port() != first
        last_port_path(orange_home).write_text(str(first), encoding="ascii")
    last_port_path(orange_home).write_text("nonsense", encoding="ascii")
    assert port() > 0


def test_lock_released_after_failed_prepare(live_settings: ServerSettings, orange_home: Path) -> None:
    first = OrangeServer(live_settings, enable_jobs=False).prepare()
    try:
        with pytest.raises(ServerAlreadyRunning):
            OrangeServer(live_settings, enable_jobs=False).prepare()
    finally:
        first.cleanup()
    second = OrangeServer(live_settings, enable_jobs=False).prepare()
    second.cleanup()
    assert not instance_running(orange_home)


def test_stale_server_json_is_replaced(live_settings: ServerSettings, orange_home: Path) -> None:
    write_server_json(orange_home, {"pid": 999999, "url": "http://127.0.0.1:1", "token": "old"})
    assert stop_server(orange_home) == "not_running"
    assert read_server_json(orange_home) is None
    write_server_json(orange_home, {"pid": 999999, "url": "http://127.0.0.1:1", "token": "old"})
    server = OrangeServer(live_settings, enable_jobs=False).prepare()
    try:
        assert read_server_json(orange_home) is None  # removed: we own the lock
    finally:
        server.cleanup()


def test_server_json_written_0600(orange_home: Path) -> None:
    path = write_server_json(orange_home, {"pid": 1, "token": "t"})
    assert _mode(path) == 0o600
    assert json.loads(path.read_text(encoding="utf-8"))["token"] == "t"


@pytest.mark.skipif(not unix_sockets_supported(), reason="no AF_UNIX")
def test_long_socket_paths_fall_back_to_a_private_temp_dir(tmp_path: Path) -> None:
    deep = tmp_path / ("x" * 60) / ("y" * 60)
    deep.mkdir(parents=True)
    sock, path, temp_dir = bind_unix(deep / "server.sock")
    try:
        assert temp_dir is not None and path.parent == temp_dir
        assert len(os.fsencode(str(path))) <= MAX_UNIX_PATH
        assert _mode(temp_dir) == 0o700 and _mode(path) == 0o600
    finally:
        sock.close()
        path.unlink()
        temp_dir.rmdir()


def test_cli_status_and_stop_when_not_running(orange_home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--status"]) == 3
    status = json.loads(capsys.readouterr().out)
    assert status["running"] is False
    assert main(["--stop"]) == 0
    assert "No Orange server is running" in capsys.readouterr().out


def test_cli_refuses_insecure_bind(orange_home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--host", "0.0.0.0", "--status"]) == 1
    assert "insecure-remote" in capsys.readouterr().err


def test_access_log_filter_strips_query_strings() -> None:
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5", "GET", "/?code=SECRETCODE", "1.1", 200),
        None,
    )
    AccessLogFilter().filter(record)
    assert "SECRETCODE" not in record.getMessage()
    config = log_config("info")
    assert (
        "redact" in config["handlers"]["access"]["filters"]
        and "access" in config["handlers"]["access"]["filters"]
    )
    assert config["loggers"]["httpx"]["level"] == "WARNING"


@pytest.mark.slow
@pytest.mark.timeout(90)
def test_detach_status_stop_subprocess(orange_home: Path) -> None:
    env = {**os.environ, "ORANGE_HOME": str(orange_home), "ORANGE_SECRETS_BACKEND": "memory"}

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "orange_server", *args],
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    started = run("--detach", "--port", "0", "--no-jobs")
    assert started.returncode == 0, started.stderr + started.stdout
    try:
        info = read_server_json(orange_home)
        assert info is not None and str(info["url"]) in started.stdout
        assert info["token"] not in started.stdout
        status = run("--status")
        assert status.returncode == 0
        assert json.loads(status.stdout)["reachable"] is True
        again = run("--detach", "--port", "0", "--no-jobs")
        assert again.returncode == 1
        log_text = (orange_home / "logs" / "server.log").read_text(encoding="utf-8")
        assert info["token"] not in log_text
    finally:
        stopped = run("--stop")
    assert stopped.returncode == 0
    assert run("--status").returncode == 3
    assert read_server_json(orange_home) is None
