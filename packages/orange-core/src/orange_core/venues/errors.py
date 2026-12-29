"""Errors of the venues area. Messages: ``errors.<code>`` in ``content/locales/<loc>/errors.venues.json``."""

from __future__ import annotations

from orange_core.errors import NotFoundError, OrangeError, ValidationFailed

__all__ = [
    "CcfFileRejected",
    "CcfSiteRefused",
    "ImportsBusy",
    "IncomparableTiers",
    "InvalidTier",
    "ProfileBuiltin",
    "ProfileCollision",
    "ProfileConflict",
    "ProfileFileLink",
    "ProfileInUse",
    "ProfileInvalid",
    "ProfileSharedFile",
    "ProfilesBusy",
    "RankListNotFound",
    "UnknownBasisSystem",
    "UnknownSystem",
    "VenueAssessmentFailed",
    "VenueDownloadFailed",
    "VenueHostRefused",
    "VenueImportError",
    "VenueNotFound",
    "VenuesOffline",
]


class VenueNotFound(NotFoundError):
    """No venue / tier profile with this id in any layer."""

    code = "venues.not_found"


class ProfileInvalid(ValidationFailed):
    """A venue profile YAML file does not validate."""

    code = "venues.profile_invalid"


class UnknownSystem(NotFoundError):
    """The evaluation system id is not in the registry (``orange_core.venues.systems``)."""

    code = "venues.unknown_system"


class InvalidTier(ValidationFailed):
    """The tier label does not exist in the given evaluation system."""

    code = "venues.invalid_tier"


class IncomparableTiers(OrangeError):
    """Tiers of different evaluation systems have no common order (plan §1.2 R3)."""

    code = "venues.incomparable_tiers"
    http_status = 422


class VenueImportError(OrangeError):
    """A ranking list could not be imported (unreadable file, bad payload, HTTP failure)."""

    code = "venues.import_failed"
    http_status = 422


class VenueAssessmentFailed(OrangeError):
    """Every judge of a venue assessment failed, so no verdict could be produced."""

    code = "venues.assessment_failed"
    http_status = 502


class UnknownBasisSystem(ValidationFailed):
    """``[venues] systems`` names a system that is neither registered nor found in an imported list
    (422: the request body is wrong; :class:`UnknownSystem` is the 404 of a lookup)."""

    code = "venues.unknown_system"


class RankListNotFound(NotFoundError):
    """No imported ranking list with this key (``<system>-<edition>``) in ``~/.orange/venues/imports``."""

    code = "venues.import_not_found"


class VenuesOffline(OrangeError):
    """A ranking-list download was asked for while the network is off for literature data
    (``[literature] external_search = "off"``) or Orange runs in demo mode."""

    code = "venues.offline"
    http_status = 409


class VenueDownloadFailed(OrangeError):
    """A ranking-list download failed (network error, unexpected content, size limit, parse sanity check)."""

    code = "venues.download_failed"
    http_status = 502


class ImportsBusy(OrangeError):
    """Another Orange process (the CLI, another server) holds the lock of ``~/.orange/venues/imports``
    for longer than the lock timeout; nothing was changed."""

    code = "venues.imports_busy"
    http_status = 409


class VenueHostRefused(VenueImportError):
    """A download was sent (redirected) to a host it does not name; Orange refused to contact it."""

    code = "venues.host_refused"
    http_status = 502


class CcfSiteRefused(VenueImportError):
    """www.ccf.org.cn refused the automatic download (bot protection) and nothing else could be saved."""

    code = "venues.ccf_site_refused"
    http_status = 502


class CcfFileRejected(VenueImportError):
    """The PDF given by the user is not usable as the CCF list; nothing was imported."""

    code = "venues.ccf_file_rejected"
    http_status = 422


class ProfileCollision(OrangeError):
    """The id is already defined in this or a lower layer: saving needs ``replace``."""

    code = "venues.profile_collision"
    http_status = 409


class ProfileConflict(OrangeError):
    """The profile file is not the one the change was based on (saved elsewhere, edited by hand, gone,
    or a file of that name already exists); nothing was changed."""

    code = "venues.profile_conflict"
    http_status = 409


class ProfileInUse(OrangeError):
    """A target, research point or paper uses the profile (``details.usage``); deleting needs ``force``."""

    code = "venues.profile_in_use"
    http_status = 409


class ProfileSharedFile(OrangeError):
    """The file holds several profiles: it can only be edited as text."""

    code = "venues.profile_shared_file"
    http_status = 409


class ProfilesBusy(OrangeError):
    """Another Orange process holds the lock of the profile folder; nothing was changed."""

    code = "venues.profiles_busy"
    http_status = 409


class ProfileBuiltin(OrangeError):
    """Built-in profiles are never changed."""

    code = "venues.profile_builtin"
    http_status = 409


class ProfileFileLink(OrangeError):
    """The path is (or passes through) a symbolic link: Orange does not read or write through it."""

    code = "venues.profile_file_link"
    http_status = 422
