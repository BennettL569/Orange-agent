"""Errors of the venues area. Messages: ``errors.<code>`` in ``content/locales/<loc>/errors.venues.json``."""

from __future__ import annotations

from orange_core.errors import NotFoundError, OrangeError, ValidationFailed

__all__ = [
    "IncomparableTiers",
    "InvalidTier",
    "ProfileInvalid",
    "UnknownSystem",
    "VenueAssessmentFailed",
    "VenueImportError",
    "VenueNotFound",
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
