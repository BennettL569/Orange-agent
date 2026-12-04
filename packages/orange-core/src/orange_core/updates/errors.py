"""Errors of the update check, the pre-update backup and ``orange self update`` (codes ``updates.*``)."""

from __future__ import annotations

from orange_core.errors import OrangeError, ValidationFailed

__all__ = [
    "BackupFailed",
    "FeedLocationInvalid",
    "InstallerUnverified",
    "ReleaseNotInstallable",
    "UpdateError",
    "UpdateFeedInvalid",
    "UpdateFeedNotFound",
    "UpdateFeedUnavailable",
    "UpdatesOffline",
]


class UpdateError(OrangeError):
    code = "updates.error"
    http_status = 500


class UpdateFeedNotFound(UpdateError):
    """The release feed answered 404 (or a local feed file is missing): no release has been published
    yet, or the repository is private and its releases need a login."""

    code = "updates.feed_not_found"
    http_status = 502


class UpdateFeedUnavailable(UpdateError):
    """The release feed could not be read (network error, HTTP error other than 404, too large)."""

    code = "updates.feed_unavailable"
    http_status = 502


class UpdateFeedInvalid(UpdateError):
    """The release feed is not a list of releases in the expected JSON shape."""

    code = "updates.feed_invalid"
    http_status = 502


class FeedLocationInvalid(ValidationFailed):
    """``[updates] feed_url`` / ``ORANGE_UPDATE_FEED`` is not an https URL, a file:// URL or an absolute path."""

    code = "updates.feed_location_invalid"


class UpdatesOffline(UpdateError):
    """Demo mode never touches the network, so the server does not check for updates in it."""

    code = "updates.offline"
    http_status = 409


class ReleaseNotInstallable(UpdateError):
    """The release has no ``SHA256SUMS`` / ``install.sh`` (not made by ``scripts/build_release.sh``)."""

    code = "updates.release_not_installable"
    http_status = 422


class InstallerUnverified(UpdateError):
    """The release's ``install.sh`` is missing from its ``SHA256SUMS`` or does not match it."""

    code = "updates.installer_unverified"
    http_status = 422


class BackupFailed(UpdateError):
    """The backup before an update could not be completed (``details`` name what failed)."""

    code = "updates.backup_failed"
    http_status = 500
