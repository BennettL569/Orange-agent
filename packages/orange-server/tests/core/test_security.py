"""M0 P1-8 security self-test (plan §5.17): Host / Origin / CSRF header / auth / sessions / logs."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from fastapi.testclient import TestClient
from orange_core.secrets import RedactingFilter, redact
from orange_server.app import create_app
from orange_server.auth import COOKIE_NAME, AuthState
from orange_server.security import host_allowed
from orange_server.settings import InsecureBind, ServerSettings

PORT = 8765


def bearer(state: Any) -> dict[str, str]:
    return {"Authorization": f"Bearer {state.auth.token}"}


# --- Host header (DNS rebinding) --------------------------------------------------------------
@pytest.mark.parametrize(
    "host",
    [
        "evil.example:8765",
        "127.0.0.1:9999",
        "localhost",
        "orange",
        "127.0.0.1.nip.io:8765",
        "192.168.1.5:8765",
    ],
)
def test_wrong_host_is_refused(client: TestClient, state: Any, err: Any, host: str) -> None:
    response = client.get("/api/version", headers={"Host": host})
    err(response, 403, "security.host_not_allowed")
    response = client.get("/api/workspaces", headers={"Host": host, **bearer(state)})
    err(response, 403, "security.host_not_allowed")


@pytest.mark.parametrize("host", ["127.0.0.1:8765", "localhost:8765", "[::1]:8765"])
def test_loopback_hosts_are_accepted(client: TestClient, host: str) -> None:
    assert client.get("/api/version", headers={"Host": host}).status_code == 200


def test_static_pages_are_also_host_checked(client: TestClient, err: Any) -> None:
    err(client.get("/", headers={"Host": "attacker.test:8765"}), 403, "security.host_not_allowed")


def test_host_rules_unit() -> None:
    assert host_allowed("127.0.0.1", 8765, server_port=8765, via_socket=False)
    assert not host_allowed("127.0.0.1", 8766, server_port=8765, via_socket=False)
    # the unix-socket name is only valid without a TCP client
    assert host_allowed("orange", None, server_port=8765, via_socket=True)
    assert not host_allowed("orange", None, server_port=8765, via_socket=False)
    assert not host_allowed("orange", 8765, server_port=8765, via_socket=True)
    # IP literals only with --insecure-remote; DNS names never
    assert not host_allowed("10.0.0.2", 8765, server_port=8765, via_socket=False)
    assert host_allowed("10.0.0.2", 8765, server_port=8765, via_socket=False, insecure_remote=True)
    assert not host_allowed("evil.test", 8765, server_port=8765, via_socket=False, insecure_remote=True)
    assert host_allowed(
        "tunnel.local", 8765, server_port=8765, via_socket=False, extra_hosts=("tunnel.local",)
    )


# --- Origin -----------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "origin", ["http://evil.example", "http://127.0.0.1:9999", "null", "http://localhost:3000", "file://"]
)
def test_foreign_origin_is_refused(client: TestClient, state: Any, err: Any, origin: str) -> None:
    headers = {"Origin": origin, "X-Orange-Client": "web", **bearer(state)}
    err(
        client.post("/api/workspaces", json={"path": "/x"}, headers=headers),
        403,
        "security.origin_not_allowed",
    )
    err(client.get("/api/workspaces", headers=headers), 403, "security.origin_not_allowed")


def test_own_origin_is_accepted(client: TestClient, state: Any) -> None:
    for origin in ("http://127.0.0.1:8765", "http://localhost:8765"):
        response = client.get("/api/workspaces", headers={"Origin": origin, **bearer(state)})
        assert response.status_code == 200, response.text


def test_cross_site_fetch_metadata_is_refused(client: TestClient, state: Any, err: Any) -> None:
    for site in ("cross-site", "same-site"):
        response = client.get("/api/workspaces", headers={"Sec-Fetch-Site": site, **bearer(state)})
        err(response, 403, "security.origin_not_allowed")
    ok = client.get("/api/workspaces", headers={"Sec-Fetch-Site": "same-origin", **bearer(state)})
    assert ok.status_code == 200
    # a navigation to the web UI from elsewhere (link in a mail) still works
    assert (
        client.get("/", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"}).status_code
        == 200
    )


# --- X-Orange-Client (CSRF) -------------------------------------------------------------------
@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
def test_mutation_without_client_header_is_refused(
    client: TestClient, state: Any, err: Any, method: str
) -> None:
    response = client.request(method, "/api/workspaces", json={"path": "/tmp/x"}, headers=bearer(state))
    err(response, 403, "security.client_header_missing")


def test_mutation_with_bad_client_header_is_refused(client: TestClient, state: Any, err: Any) -> None:
    headers = {"X-Orange-Client": "bad value!", **bearer(state)}
    err(
        client.post("/api/workspaces", json={"path": "/x"}, headers=headers),
        403,
        "security.client_header_missing",
    )


def test_session_exchange_needs_client_header(client: TestClient, err: Any) -> None:
    err(client.post("/api/auth/session", json={"code": "x"}), 403, "security.client_header_missing")


# --- authentication ---------------------------------------------------------------------------
def test_no_auth_is_401(client: TestClient, err: Any) -> None:
    err(client.get("/api/workspaces"), 401, "auth.required")
    err(
        client.post("/api/workspaces", json={"path": "/x"}, headers={"X-Orange-Client": "web"}),
        401,
        "auth.required",
    )
    err(client.get("/api/openapi.json"), 401, "auth.required")
    err(client.get("/api/doctor"), 401, "auth.required")


def test_wrong_token_is_401(client: TestClient, err: Any) -> None:
    err(client.get("/api/workspaces", headers={"Authorization": "Bearer nope"}), 401, "auth.required")
    err(client.get("/api/workspaces", headers={"Authorization": "Basic Zm9vOmJhcg=="}), 401, "auth.required")
    client.cookies.set(COOKIE_NAME, "forged")
    err(client.get("/api/workspaces"), 401, "auth.required")
    client.cookies.clear()


def test_public_endpoints(client: TestClient) -> None:
    assert client.get("/api/version").status_code == 200
    assert client.get("/").status_code == 200


def test_cookie_session_flow_with_single_use_code(client: TestClient, state: Any, err: Any) -> None:
    minted = client.post("/api/auth/code", headers={"X-Orange-Client": "cli", **bearer(state)})
    assert minted.status_code == 200, minted.text
    body = minted.json()
    code = body["code"]
    assert body["expires_in"] == 120
    assert body["url"] == f"http://127.0.0.1:{PORT}/?code={code}"
    assert state.auth.token not in body["url"]

    exchanged = client.post("/api/auth/session", json={"code": code}, headers={"X-Orange-Client": "web"})
    assert exchanged.status_code == 204
    cookie_header = exchanged.headers["set-cookie"]
    assert f"{COOKIE_NAME}=" in cookie_header
    assert "HttpOnly" in cookie_header
    assert "SameSite=strict" in cookie_header or "SameSite=Strict" in cookie_header
    sid = exchanged.cookies[COOKIE_NAME]
    assert sid != state.auth.token

    # the cookie authenticates API calls (no bearer)
    client.cookies.clear()
    client.cookies.set(COOKIE_NAME, sid)
    assert client.get("/api/workspaces").status_code == 200
    # ... and mutations still need the CSRF header
    err(client.post("/api/workspaces", json={"path": "/x"}), 403, "security.client_header_missing")

    # single use
    again = client.post("/api/auth/session", json={"code": code}, headers={"X-Orange-Client": "web"})
    err(again, 401, "auth.invalid_code")

    # a browser session cannot mint new codes
    err(client.post("/api/auth/code", headers={"X-Orange-Client": "web"}), 403, "auth.bearer_required")

    # sign out
    out = client.delete("/api/auth/session", headers={"X-Orange-Client": "web"})
    assert out.status_code == 204
    client.cookies.clear()
    client.cookies.set(COOKIE_NAME, sid)
    err(client.get("/api/workspaces"), 401, "auth.required")
    client.cookies.clear()


def test_unknown_code_is_401(client: TestClient, err: Any) -> None:
    err(
        client.post("/api/auth/session", json={"code": "nope"}, headers={"X-Orange-Client": "web"}),
        401,
        "auth.invalid_code",
    )
    err(
        client.post("/api/auth/session", json={}, headers={"X-Orange-Client": "web"}),
        422,
        "validation_failed",
    )


def test_codes_and_sessions_expire() -> None:
    now = [1000.0]
    auth = AuthState(code_ttl_s=120, session_ttl_s=60, clock=lambda: now[0])
    code = auth.mint_code()
    now[0] += 121
    assert not auth.consume_code(code)
    code = auth.mint_code()
    assert auth.consume_code(code)
    assert not auth.consume_code(code)
    sid = auth.create_session()
    assert auth.check_session(sid) is not None
    now[0] += 61
    assert auth.check_session(sid) is None
    assert "token" not in repr(auth) or auth.token not in repr(auth)


# --- response headers -------------------------------------------------------------------------
def test_security_headers(client: TestClient, state: Any) -> None:
    api = client.get("/api/workspaces", headers=bearer(state))
    assert api.headers["x-content-type-options"] == "nosniff"
    assert api.headers["cache-control"] == "no-store"
    assert api.headers["cross-origin-resource-policy"] == "same-origin"
    assert api.headers["x-frame-options"] == "DENY"
    assert "access-control-allow-origin" not in api.headers
    page = client.get("/")
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert page.headers["referrer-policy"] == "no-referrer"


def test_cors_preflight_from_foreign_origin_is_refused(client: TestClient, err: Any) -> None:
    response = client.options(
        "/api/workspaces",
        headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "POST"},
    )
    err(response, 403, "security.origin_not_allowed")


# --- binding ----------------------------------------------------------------------------------
def test_non_loopback_bind_needs_insecure_remote(orange_home: Any) -> None:
    with pytest.raises(InsecureBind):
        ServerSettings(host="0.0.0.0", home=orange_home).check_bind()
    ServerSettings(host="0.0.0.0", home=orange_home, insecure_remote=True).check_bind()
    ServerSettings(host="127.0.0.1", home=orange_home).check_bind()
    ServerSettings(host="::1", home=orange_home).check_bind()


def test_insecure_remote_accepts_ip_literal_hosts(orange_home: Any, fake_runtime: Any) -> None:
    settings = ServerSettings(host="0.0.0.0", port=PORT, home=orange_home, insecure_remote=True)
    app = create_app(settings, runtime_factory=lambda: fake_runtime, enable_jobs=False)
    with TestClient(app, base_url=f"http://192.168.1.7:{PORT}") as c:
        assert c.get("/api/version").status_code == 200
        assert c.get("/api/version", headers={"Host": f"rebind.example:{PORT}"}).status_code == 403


# --- secrets in logs --------------------------------------------------------------------------
def test_token_never_in_logs(
    client: TestClient, state: Any, caplog: pytest.LogCaptureFixture, tmp_path: Any
) -> None:
    token = state.auth.token
    caplog.set_level(logging.DEBUG)
    headers = {"X-Orange-Client": "cli", **bearer(state)}
    client.get("/api/workspaces", headers=bearer(state))
    client.post("/api/workspaces", json={"path": str(tmp_path / "w"), "init": True}, headers=headers)
    client.get("/api/workspaces", headers={"Authorization": f"Bearer {token}x"})
    client.get("/api/version", headers={"Host": "evil:1"})
    code = client.post("/api/auth/code", headers=headers).json()["code"]
    client.post("/api/auth/session", json={"code": code}, headers={"X-Orange-Client": "web"})
    client.get(f"/?code={code}")
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert token not in text
    # anything that would be logged is redacted (the token is registered as a secret value)
    assert token not in redact(f"Authorization: Bearer {token}")
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "token=%s", (token,), None)
    RedactingFilter().filter(record)
    assert token not in record.getMessage()
    # the token is never part of a response either
    for response in (
        client.get("/api/workspaces", headers=bearer(state)),
        client.get("/api/doctor", headers=bearer(state)),
    ):
        assert token not in response.text
