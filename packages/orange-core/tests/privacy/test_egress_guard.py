"""The test egress guard itself (plan §5.18): it blocks and records non-local destinations, lets
loopback and Unix sockets through, and sees asyncio / httpx connections and DNS lookups."""

from __future__ import annotations

import asyncio
import socket
import tempfile
import threading
from pathlib import Path

import httpx
import pytest
from orange_core.testing_egress import EgressBlocked, EgressGuard, is_local_host

PUBLIC_IP = "192.0.2.10"  # TEST-NET-1: never routed; the guard refuses before any packet anyway


def test_local_host_rule() -> None:
    for host in ("localhost", "127.0.0.1", "127.8.9.1", "::1", "0.0.0.0", "::ffff:127.0.0.1", None, ""):
        assert is_local_host(host), host
    for host in ("example.org", "10.0.0.9", "192.168.1.2", "api.openalex.org", "<broadcast>", PUBLIC_IP):
        assert not is_local_host(host), host


def test_blocks_and_records_public_host(egress_guard: EgressGuard) -> None:
    with pytest.raises(EgressBlocked):
        socket.create_connection(("example.org", 443), timeout=1)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(OSError):
            sock.connect((PUBLIC_IP, 443))
        with pytest.raises(EgressBlocked):
            sock.connect_ex((PUBLIC_IP, 80))
    finally:
        sock.close()
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        with pytest.raises(EgressBlocked):
            udp.sendto(b"x", (PUBLIC_IP, 53))
    finally:
        udp.close()
    kinds = {(a.host, a.kind) for a in egress_guard.attempts}
    assert ("example.org", "create_connection") in kinds
    assert (PUBLIC_IP, "connect") in kinds and (PUBLIC_IP, "sendto") in kinds
    attempt = next(a for a in egress_guard.attempts if a.kind == "create_connection")
    assert attempt.port == 443 and attempt.stack and attempt.stack[0] == __name__
    assert [a.kind for a in egress_guard.violations({"example.org"})] == ["connect", "connect_ex", "sendto"]


def test_dns_lookups_are_blocked(egress_guard: EgressGuard) -> None:
    for call in (
        lambda: socket.getaddrinfo("api.example.com", 443),
        lambda: socket.gethostbyname("api.example.com"),
        lambda: socket.gethostbyname_ex("api.example.com"),
    ):
        with pytest.raises(EgressBlocked):
            call()
    assert {a.kind for a in egress_guard.attempts} == {"dns"}
    assert socket.getaddrinfo("localhost", 80)  # local names resolve


def test_loopback_and_unix_sockets_pass(egress_guard: EgressGuard) -> None:
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    accepted: list[socket.socket] = []
    thread = threading.Thread(target=lambda: accepted.append(server.accept()[0]))
    thread.start()
    client = socket.create_connection(("127.0.0.1", port), timeout=5)
    thread.join(5)
    client.close()
    for s in accepted:
        s.close()
    server.close()

    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:  # AF_UNIX paths must be short
        path = str(Path(tmp) / "s.sock")
        unix_server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        unix_server.bind(path)
        unix_server.listen(1)
        unix_client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        unix_client.connect(path)
        unix_client.close()
        unix_server.close()
    assert egress_guard.attempts == []


async def test_asyncio_and_httpx_are_seen(egress_guard: EgressGuard) -> None:
    with pytest.raises(OSError):
        await asyncio.open_connection(PUBLIC_IP, 443)  # an IP: no DNS, straight to sock_connect
    with pytest.raises(OSError):
        await asyncio.open_connection("api.example.com", 443)  # loop.getaddrinfo → socket.getaddrinfo
    async with httpx.AsyncClient(trust_env=False) as client:
        with pytest.raises(httpx.ConnectError):
            await client.get("https://api.example.net/works")
    hosts = egress_guard.hosts()
    assert {PUBLIC_IP, "api.example.com", "api.example.net"} <= hosts


def test_sync_httpx_is_seen(egress_guard: EgressGuard) -> None:
    with pytest.raises(httpx.ConnectError):
        httpx.get("https://sync.example.net/", trust_env=False)
    assert egress_guard.hosts() == {"sync.example.net"}


def test_uninstall_restores() -> None:
    original = socket.socket.connect, socket.getaddrinfo, socket.create_connection
    with EgressGuard():
        assert socket.getaddrinfo is not original[1]
    assert (socket.socket.connect, socket.getaddrinfo, socket.create_connection) == original
