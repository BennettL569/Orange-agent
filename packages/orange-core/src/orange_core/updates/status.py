"""The update check, its cached result and the reminders (plan §5.16: never update silently, remind).

``check_for_update`` reads the feed (``orange self check``, ``orange self update``, the web "Check now"
button, or the server's daily check when ``[updates] auto_check = true``) and writes the result to
``<ORANGE_HOME>/cache/update-check.json`` (:class:`UpdateStatus`). Everything else only reads that file:
the reminder line of the CLI (:func:`due_reminder`), ``GET /api/updates`` and the web banner. A failed
check keeps the last successful result and records the error next to it.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, ValidationError

from orange_core.clock import utcnow
from orange_core.paths import HomePaths, ensure_private_dir, orange_home
from orange_core.updates.errors import UpdateError
from orange_core.updates.feed import Channel, Release, fetch_feed, select_release
from orange_core.updates.versions import parse_version

__all__ = [
    "AUTO_CHECK_INTERVAL",
    "NUDGE_AFTER",
    "NUDGE_REPEAT",
    "REMIND_REPEAT",
    "CheckError",
    "Reminder",
    "UpdateStatus",
    "auto_check_due",
    "check_for_update",
    "check_releases",
    "due_reminder",
    "is_newer",
    "read_status",
    "record_reminder",
    "write_status",
]

log = logging.getLogger(__name__)

STATUS_FORMAT = 1
#: The server's automatic check (``auto_check``) runs when the last attempt is at least this old.
AUTO_CHECK_INTERVAL = timedelta(hours=24)
#: "Orange X is available" at most once per this interval and version.
REMIND_REPEAT = timedelta(hours=24)
#: Without automatic checks, suggest a check when the last one (or the installation) is this old …
NUDGE_AFTER = timedelta(days=30)
#: … at most once per this interval.
NUDGE_REPEAT = timedelta(days=7)


class CheckError(BaseModel):
    code: str
    message: str


class UpdateStatus(BaseModel):
    """``<ORANGE_HOME>/cache/update-check.json``."""

    format: int = STATUS_FORMAT
    channel: Channel = "stable"
    feed: str = ""
    current_version: str = ""
    """The version that made the last successful check."""
    checked_at: datetime | None = None
    """Time of the last successful check."""
    latest: Release | None = None
    """Newest release of :attr:`channel` at :attr:`checked_at` (``None``: the feed has none)."""
    error: CheckError | None = None
    """The last attempt failed (the fields above still describe the last successful one)."""
    error_at: datetime | None = None
    reminded_at: datetime | None = None
    reminded_version: str | None = None
    nudged_at: datetime | None = None

    def update_for(self, version: str, channel: Channel) -> Release | None:
        """The release to offer to an installed ``version`` on ``channel`` (``None``: nothing newer known)."""
        if self.latest is None or self.channel != channel or not is_newer(self.latest.version, version):
            return None
        return self.latest

    @property
    def last_attempt(self) -> datetime | None:
        times = [t for t in (self.checked_at, self.error_at) if t is not None]
        return max(times) if times else None


def is_newer(candidate: str, installed: str) -> bool:
    """``candidate`` is a newer version than ``installed`` (unparseable versions are never newer)."""
    a, b = parse_version(candidate), parse_version(installed)
    return a is not None and b is not None and a > b


def _status_path(home: Path | None) -> Path:
    return HomePaths(home if home is not None else orange_home(create=False)).update_check


def read_status(home: Path | None = None) -> UpdateStatus | None:
    """The cached status, or ``None`` (no check yet, or an unreadable file: logged, never raised)."""
    path = _status_path(home)
    try:
        return UpdateStatus.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        return None
    except (OSError, ValidationError, ValueError) as exc:
        log.info("ignoring %s: %s", path, exc)
        return None


def write_status(status: UpdateStatus, home: Path | None = None) -> Path:
    """Write the status atomically (mode 0600)."""
    path = _status_path(home)
    ensure_private_dir(path.parent.parent)
    ensure_private_dir(path.parent)
    fd, tmp = tempfile.mkstemp(prefix=".update-check.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(status.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


def check_for_update(
    current_version: str,
    *,
    channel: Channel,
    feed: str,
    home: Path | None = None,
    client: httpx.Client | None = None,
    now: datetime | None = None,
) -> UpdateStatus:
    """Read the feed now and cache the result. A failure is cached as :attr:`UpdateStatus.error` and
    raised (``UpdateFeed*`` errors)."""
    return check_releases(current_version, channel=channel, feed=feed, home=home, client=client, now=now)[0]


def check_releases(
    current_version: str,
    *,
    channel: Channel,
    feed: str,
    home: Path | None = None,
    client: httpx.Client | None = None,
    now: datetime | None = None,
) -> tuple[UpdateStatus, list[Release]]:
    """:func:`check_for_update` that also returns every release of the feed (``orange self update
    --version``)."""
    now = now or utcnow()
    previous = read_status(home) or UpdateStatus()
    keep = previous.model_dump(include={"reminded_at", "reminded_version", "nudged_at"})
    try:
        releases = fetch_feed(feed, client=client)
    except UpdateError as exc:
        failed = previous.model_copy(
            update={"error": CheckError(code=exc.code, message=exc.message), "error_at": now}
        )
        try:
            write_status(failed, home)
        except OSError as write_exc:  # the check's own error matters more
            log.info("could not record the failed update check: %s", write_exc)
        raise
    status = UpdateStatus(
        channel=channel,
        feed=feed,
        current_version=current_version,
        checked_at=now,
        latest=select_release(releases, channel),
        **keep,
    )
    write_status(status, home)
    return status, releases


def auto_check_due(
    status: UpdateStatus | None, *, now: datetime, interval: timedelta = AUTO_CHECK_INTERVAL
) -> bool:
    """The server's daily check is due: no attempt yet, or the last one (successful or not) is old enough."""
    last = status.last_attempt if status is not None else None
    return last is None or now - last >= interval


class Reminder(BaseModel):
    """What the CLI says after a command (:func:`due_reminder`)."""

    kind: Literal["update", "check"]
    current: str
    version: str | None = None
    """``update``: the newer version."""
    days: int | None = None
    """``check``: days since the last check (or the installation)."""


def due_reminder(
    status: UpdateStatus | None,
    *,
    current_version: str,
    channel: Channel,
    remind: bool,
    auto_check: bool,
    installed_at: datetime | None,
    now: datetime,
) -> Reminder | None:
    """The reminder to show now, if any.

    * ``update``: the last check found a newer version of ``channel`` than the installed one; at most once
      per :data:`REMIND_REPEAT` and version.
    * ``check``: automatic checks are off and the last successful check — or the installation, when there
      never was one — is older than :data:`NUDGE_AFTER`; at most once per :data:`NUDGE_REPEAT`. Without
      either date (a development checkout) there is no such reminder.
    """
    if not remind:
        return None
    if status is not None:
        offer = status.update_for(current_version, channel)
        if offer is not None:
            recent = status.reminded_at is not None and now - status.reminded_at < REMIND_REPEAT
            if recent and status.reminded_version == offer.version:
                return None
            return Reminder(kind="update", current=current_version, version=offer.version)
    if auto_check:
        return None
    last = status.checked_at if status is not None and status.checked_at is not None else installed_at
    if last is None or now - last < NUDGE_AFTER:
        return None
    if status is not None and status.nudged_at is not None and now - status.nudged_at < NUDGE_REPEAT:
        return None
    return Reminder(kind="check", current=current_version, days=(now - last).days)


def record_reminder(reminder: Reminder, *, now: datetime, home: Path | None = None) -> None:
    """Remember that ``reminder`` was shown (so it is not repeated at once)."""
    status = read_status(home) or UpdateStatus()
    if reminder.kind == "update":
        status = status.model_copy(update={"reminded_at": now, "reminded_version": reminder.version})
    else:
        status = status.model_copy(update={"nudged_at": now})
    write_status(status, home)
