"""``GET /updates`` and ``POST /updates/check`` — new Orange versions (plan §5.16; :mod:`orange_core.updates`).

* ``GET /updates`` — the installed version, the update settings (``[updates]`` of the app config) and the
  cached result of the last check (``<ORANGE_HOME>/cache/update-check.json``). No network.
* ``POST /updates/check`` — read the release feed now (the web Settings "Check now" button) and answer
  like ``GET``. Demo mode never touches the network: 409 ``updates.offline`` unless the release list is a
  local file (the same rule as ``orange self check``: ``ensure_feed_allowed``). Feed errors: 502
  ``updates.feed_not_found`` (no release published yet, or a private repository) /
  ``updates.feed_unavailable`` / ``updates.feed_invalid``; a bad ``feed_url``: 422.

The server never installs anything: the web page shows the release and ``orange self update`` (which asks,
backs up, installs and migrates). When ``[updates] auto_check`` is on (off by default, so a fresh
installation makes no request), :func:`update_check_loop` checks about once a day while the server runs;
the CLI and the web banner then remind. Disabled for tests with ``state.extras["update_check"] = False``.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter
from orange_core.clock import utcnow
from orange_core.updates import (
    FeedLocationInvalid,
    UpdateError,
    auto_check_due,
    check_for_update,
    ensure_feed_allowed,
    feed_host,
    read_status,
    resolve_feed,
)

from orange_server import __version__
from orange_server.routes import StateDep
from orange_server.state import AppState

__all__ = ["UPDATE_COMMAND", "router", "update_check_loop", "updates_json"]

log = logging.getLogger(__name__)

router = APIRouter(tags=["updates"])

#: What the web page tells the user to run (it backs up, installs and migrates; never automatic).
UPDATE_COMMAND = "orange self update"
#: How often the background loop looks whether the daily check is due.
LOOP_INTERVAL_S = 3600.0
#: The first look waits a little so that starting the server stays quick and quiet.
LOOP_FIRST_DELAY_S = 120.0


def _demo(state: AppState) -> bool:
    return state.settings.runtime_mode == "demo"


def updates_json(state: AppState) -> dict[str, Any]:
    """The answer of ``GET /updates`` (also of ``POST /updates/check``)."""
    settings = state.app_config.updates
    status = read_status(state.settings.home)
    host: str | None = None
    feed_error: dict[str, Any] | None = None
    try:
        host = feed_host(resolve_feed(settings.feed_url))
    except FeedLocationInvalid as exc:
        feed_error = {"code": exc.code, "message": exc.message, "at": None}
    same_channel = status is not None and status.channel == settings.channel
    latest = status.latest if same_channel and status is not None else None
    offer = status.update_for(__version__, settings.channel) if status is not None else None
    error = feed_error
    if error is None and status is not None and status.error is not None:
        newer_error = status.checked_at is None or (
            status.error_at is not None and status.error_at > status.checked_at
        )
        if newer_error:
            at = status.error_at.isoformat() if status.error_at else None
            error = {"code": status.error.code, "message": status.error.message, "at": at}
    return {
        "current_version": __version__,
        "channel": settings.channel,
        "auto_check": settings.auto_check,
        "remind": settings.remind,
        "feed_host": host,
        "checked_at": status.checked_at.isoformat()
        if same_channel and status and status.checked_at
        else None,
        "latest": None
        if latest is None
        else {
            "version": latest.version,
            "tag": latest.tag,
            "prerelease": latest.is_beta,
            "published_at": latest.published_at,
            "url": latest.url,
        },
        "update_available": offer is not None,
        "error": error,
        # demo mode never touches the network: only a release list in a local file can be read there
        "can_check": not _demo(state) or (feed_error is None and host is None),
        "update_command": UPDATE_COMMAND,
    }


@router.get("/updates")
def get_updates(state: StateDep) -> dict[str, Any]:
    """Installed version, update settings and the last check's result (no network)."""
    return updates_json(state)


@router.post("/updates/check")
def post_updates_check(state: StateDep) -> dict[str, Any]:
    """Read the release feed now; the server never installs (``orange self update`` does)."""
    settings = state.app_config.updates
    feed = resolve_feed(settings.feed_url)
    ensure_feed_allowed(feed, demo=_demo(state))  # 409 updates.offline for a remote list in demo mode
    check_for_update(__version__, channel=settings.channel, feed=feed, home=state.settings.home)
    return updates_json(state)


def _check_if_due(state: AppState) -> None:
    settings = state.app_config.updates
    if not settings.auto_check:
        return
    if not auto_check_due(read_status(state.settings.home), now=utcnow()):
        return
    try:
        feed = resolve_feed(settings.feed_url)
        check_for_update(__version__, channel=settings.channel, feed=feed, home=state.settings.home)
    except (UpdateError, FeedLocationInvalid) as exc:  # recorded in the cache; the next try is in a day
        log.info("automatic update check failed: %s", exc.code)


async def update_check_loop(state: AppState) -> None:
    """The daily automatic check while the server runs (only with ``[updates] auto_check = true``; never
    in demo mode). The setting is read on every round, so turning it on or off needs no restart."""
    if _demo(state):
        return
    interval = float(state.extras.get("update_check_interval_s", LOOP_INTERVAL_S))
    await asyncio.sleep(float(state.extras.get("update_check_first_delay_s", LOOP_FIRST_DELAY_S)))
    while not state.shutting_down.is_set():
        try:
            await asyncio.to_thread(_check_if_due, state)
        except Exception:  # a broken check must not end the loop
            log.exception("automatic update check crashed")
        await asyncio.sleep(interval)
