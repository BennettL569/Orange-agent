"""New Orange versions (plan §5.16 "更新"): the release feed with its stable and beta channels, the update
check and its reminders, the backup before an update, and the release's own installer.

Orange never updates itself in the background. ``orange self update`` (orange-cli) checks the feed, asks,
backs up (:func:`make_backup`), runs the target release's ``install.sh`` (:func:`fetch_verified_installer`)
and then ``orange migrate --all`` of the new version. Checking is the only network access here and happens
on request (``orange self check|update``, the web "Check now" button) or, when ``[updates] auto_check`` is
on, about once a day from the local server. Details: ``packaging/README.md`` §8.

Modules: :mod:`.versions` (PEP 440 subset), :mod:`.feed` (feed location, parsing, channels),
:mod:`.status` (the cached check, reminders), :mod:`.backup`, :mod:`.install`, :mod:`.errors`.
"""

from __future__ import annotations

from orange_core.updates.backup import BackupManifest, WorkspaceBackup, make_backup, prune_update_backups
from orange_core.updates.errors import (
    BackupFailed,
    FeedLocationInvalid,
    InstallerUnverified,
    ReleaseFileUnavailable,
    ReleaseNotInstallable,
    UpdateError,
    UpdateFeedInvalid,
    UpdateFeedNotFound,
    UpdateFeedUnavailable,
    UpdatesOffline,
)
from orange_core.updates.feed import (
    DEFAULT_FEED_URL,
    DEFAULT_REPOSITORY,
    ENV_RUNTIME,
    ENV_UPDATE_FEED,
    Channel,
    Release,
    check_feed_location,
    demo_runtime,
    ensure_feed_allowed,
    feed_host,
    fetch_feed,
    parse_feed,
    resolve_feed,
    select_release,
)
from orange_core.updates.install import (
    fetch_verified_installer,
    installer_command,
    is_installer_managed,
    parse_sha256sums,
)
from orange_core.updates.status import (
    Reminder,
    UpdateStatus,
    auto_check_due,
    check_for_update,
    check_releases,
    due_reminder,
    is_newer,
    read_status,
    record_reminder,
    write_status,
)
from orange_core.updates.versions import Version, parse_version

__all__ = [
    "DEFAULT_FEED_URL",
    "DEFAULT_REPOSITORY",
    "ENV_RUNTIME",
    "ENV_UPDATE_FEED",
    "BackupFailed",
    "BackupManifest",
    "Channel",
    "FeedLocationInvalid",
    "InstallerUnverified",
    "Release",
    "ReleaseFileUnavailable",
    "ReleaseNotInstallable",
    "Reminder",
    "UpdateError",
    "UpdateFeedInvalid",
    "UpdateFeedNotFound",
    "UpdateFeedUnavailable",
    "UpdateStatus",
    "UpdatesOffline",
    "Version",
    "WorkspaceBackup",
    "auto_check_due",
    "check_feed_location",
    "check_for_update",
    "check_releases",
    "demo_runtime",
    "due_reminder",
    "ensure_feed_allowed",
    "feed_host",
    "fetch_feed",
    "fetch_verified_installer",
    "installer_command",
    "is_installer_managed",
    "is_newer",
    "make_backup",
    "parse_feed",
    "parse_sha256sums",
    "parse_version",
    "prune_update_backups",
    "read_status",
    "record_reminder",
    "resolve_feed",
    "select_release",
    "write_status",
]
