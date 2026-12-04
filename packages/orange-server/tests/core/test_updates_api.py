"""``GET /updates``, ``POST /updates/check`` and the daily automatic check (plan §5.16)."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from orange_core.clock import utcnow
from orange_core.config import AppConfig, save_app_config
from orange_core.updates import Release, UpdateStatus, read_status, write_status
from orange_server import __version__
from orange_server.routes import updates as updates_route


def _feed(*tags: str) -> Path:
    """Write the test isolation's feed file (``ORANGE_UPDATE_FEED``)."""
    path = Path(os.environ["ORANGE_UPDATE_FEED"])
    path.write_text(
        json.dumps(
            [
                {
                    "tag_name": tag,
                    "prerelease": "b" in tag,
                    "published_at": "2026-11-20T00:00:00Z",
                    "html_url": f"https://github.com/o/r/releases/tag/{tag}",
                    "assets": [],
                }
                for tag in tags
            ]
        ),
        encoding="utf-8",
    )
    return path


def test_get_updates_before_any_check(api: Any) -> None:
    response = api.get("/api/updates")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["current_version"] == __version__
    assert data["channel"] == "stable"
    assert data["auto_check"] is False  # no request unless the user turns it on
    assert data["remind"] is True
    assert data["checked_at"] is None and data["latest"] is None
    assert data["update_available"] is False and data["error"] is None
    assert data["can_check"] is True
    assert data["feed_host"] is None  # the tests' feed is a local file
    assert data["update_command"] == "orange self update"


def test_check_now(api: Any, orange_home: Path) -> None:
    _feed("v0.4.0b1", "v99.0.0")
    response = api.post("/api/updates/check")
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["update_available"] is True
    assert data["latest"]["version"] == "99.0.0"
    assert data["latest"]["url"] == "https://github.com/o/r/releases/tag/v99.0.0"
    assert data["checked_at"] is not None
    assert read_status(orange_home) is not None
    # the result stays cached
    assert api.get("/api/updates").json()["latest"]["version"] == "99.0.0"


def test_beta_channel_and_switching(api: Any) -> None:
    _feed("v99.1.0b1", "v99.0.0")
    api.post("/api/updates/check")
    patched = api.patch("/api/config", json={"updates": {"channel": "beta"}})
    assert patched.status_code == 200, patched.text
    data = api.get("/api/updates").json()
    assert data["channel"] == "beta"
    assert data["latest"] is None and data["update_available"] is False  # checked for another channel
    data = api.post("/api/updates/check").json()
    assert data["latest"]["version"] == "99.1.0b1" and data["latest"]["prerelease"] is True


def test_missing_release_or_private_repository(api: Any) -> None:
    response = api.post("/api/updates/check")
    assert response.status_code == 502
    assert response.json()["error"]["code"] == "updates.feed_not_found"
    data = api.get("/api/updates").json()
    assert data["error"]["code"] == "updates.feed_not_found" and data["error"]["at"] is not None


def test_feed_location_is_validated(api: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    response = api.patch("/api/config", json={"updates": {"feed_url": "http://plain.example/feed"}})
    assert response.status_code == 422
    monkeypatch.setenv("ORANGE_UPDATE_FEED", "http://plain.example/feed")
    assert api.get("/api/updates").json()["error"]["code"] == "updates.feed_location_invalid"
    assert api.post("/api/updates/check").status_code == 422


def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("demo mode made a network request")

    monkeypatch.setattr(httpx, "Client", refuse)


def test_demo_mode_never_reads_a_remote_release_list(
    api: Any, state: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(state.settings, "runtime_mode", "demo")
    monkeypatch.setenv("ORANGE_UPDATE_FEED", "https://releases.example.invalid/orange.json")
    _no_network(monkeypatch)
    data = api.get("/api/updates").json()
    assert data["can_check"] is False and data["feed_host"] == "releases.example.invalid"
    response = api.post("/api/updates/check")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "updates.offline"
    assert asyncio.run(updates_route.update_check_loop(state)) is None  # returns at once


def test_demo_mode_reads_a_local_release_list(api: Any, state: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The same rule as ``orange self check``: a release list in a local file needs no network."""
    monkeypatch.setattr(state.settings, "runtime_mode", "demo")
    _no_network(monkeypatch)
    _feed("v99.0.0")
    assert api.get("/api/updates").json()["can_check"] is True
    response = api.post("/api/updates/check")
    assert response.status_code == 200, response.text
    assert response.json()["latest"]["version"] == "99.0.0"


def test_check_needs_authentication(client: Any) -> None:
    assert client.get("/api/updates").status_code == 401
    assert client.post("/api/updates/check", headers={"X-Orange-Client": "web"}).status_code == 401


def test_automatic_check_only_when_enabled_and_due(state: Any, orange_home: Path) -> None:
    _feed("v99.0.0")
    updates_route._check_if_due(state)
    assert read_status(orange_home) is None  # auto_check is off by default
    config = AppConfig.model_validate({"updates": {"auto_check": True}})
    save_app_config(config, orange_home / "config.toml")
    updates_route._check_if_due(state)
    first = read_status(orange_home)
    assert first is not None and first.latest is not None and first.latest.version == "99.0.0"
    _feed("v99.0.1")
    updates_route._check_if_due(state)  # not due again within a day
    assert read_status(orange_home).latest.version == "99.0.0"
    write_status(first.model_copy(update={"checked_at": utcnow() - timedelta(days=2)}), orange_home)
    updates_route._check_if_due(state)
    assert read_status(orange_home).latest.version == "99.0.1"


def test_automatic_check_failure_is_recorded_not_raised(state: Any, orange_home: Path) -> None:
    save_app_config(AppConfig.model_validate({"updates": {"auto_check": True}}), orange_home / "config.toml")
    updates_route._check_if_due(state)  # no feed file: feed_not_found
    status = read_status(orange_home)
    assert status is not None and status.error is not None and status.checked_at is None


def test_loop_runs_and_stops(state: Any, orange_home: Path) -> None:
    save_app_config(AppConfig.model_validate({"updates": {"auto_check": True}}), orange_home / "config.toml")
    _feed("v99.0.0")
    state.extras.update({"update_check_first_delay_s": 0, "update_check_interval_s": 0.01})

    async def run() -> None:
        task = asyncio.create_task(updates_route.update_check_loop(state))
        for _ in range(200):
            await asyncio.sleep(0.01)
            if read_status(orange_home) is not None:
                break
        state.shutting_down.set()
        await asyncio.wait_for(task, timeout=5)

    asyncio.run(run())
    assert read_status(orange_home).latest.version == "99.0.0"


def test_cached_status_is_shown(api: Any, orange_home: Path) -> None:
    write_status(
        UpdateStatus(channel="stable", checked_at=utcnow(), latest=Release(version="99.0.0", tag="v99.0.0")),
        orange_home,
    )
    data = api.get("/api/updates").json()
    assert data["update_available"] is True and data["latest"]["version"] == "99.0.0"
