"""Error types of the Model Registry (catalog, presets, routing, providers).

Every class has a stable ``code``; localized messages live under ``errors.<code>`` in
``content/locales/<locale>/errors.models.json``. ``details`` always carries the values those
messages use as placeholders (``role``, ``provider``, ``model`` …).

Provider-resolution failures subclass :class:`orange_core.runtime_api.ModelUnavailable` so runtimes
that catch ``ModelUnavailable`` (to try the next fallback model) keep working.
"""

from __future__ import annotations

from orange_core.errors import ConflictError, NotFoundError, OrangeError, ValidationFailed
from orange_core.runtime_api import ModelUnavailable

__all__ = [
    "CatalogInvalid",
    "FamilyConflict",
    "FamilyUnknown",
    "InvalidModelRef",
    "InvalidProviderId",
    "LocalOnlyViolation",
    "ModelKindMismatch",
    "NotAPanel",
    "PanelRole",
    "PanelSingleFamily",
    "PanelTooSmall",
    "PanelUnset",
    "PresetUnknown",
    "PrivacyModeViolation",
    "ProviderBaseUrlInvalid",
    "ProviderBaseUrlMissing",
    "ProviderDisabled",
    "ProviderExists",
    "ProviderKeyMissing",
    "ProviderNotConfigured",
    "ProviderNotFound",
    "ReservedProviderId",
    "RoleUnknown",
    "RoleUnset",
    "RoleWithoutModel",
    "RoutingError",
    "SelfHostedInvalid",
    "ZdrOnlyViolation",
]


class CatalogInvalid(OrangeError):
    """``models.json``, ``providers.yaml`` or the user's ``models.toml`` is malformed."""

    code = "models.catalog_invalid"
    http_status = 500


# --- routing ------------------------------------------------------------------------------------


class RoutingError(OrangeError):
    """A role or panel cannot be routed to a model. Subclasses carry the specific code."""

    code = "models.routing_error"
    http_status = 422


class RoleUnset(RoutingError):
    """No model is configured for the role at any level (task / project / app)."""

    code = "models.role_unset"


class RoleUnknown(RoutingError):
    code = "models.role_unknown"


class RoleWithoutModel(RoutingError):
    """The role does not use an LLM (e.g. ``run_monitor``)."""

    code = "models.role_no_llm"


class InvalidModelRef(RoutingError):
    """A configured value is not ``provider:model``."""

    code = "models.invalid_ref"


class ModelKindMismatch(RoutingError):
    """A model the catalog knows does not fit the role's kind: an embedding role needs an embedding
    model, a reranking role a reranking model, a chat role neither (``details``: ``role``, ``ref``,
    ``model_type``, ``expected``)."""

    code = "models.kind_mismatch"


class PanelRole(ValidationFailed):
    """A single model or a fallback list was given for a panel role (judge, review_panel): it is configured with
    ``[models.panels]`` only (``details``: ``role``)."""

    code = "models.panel_role"


class NotAPanel(ValidationFailed):
    """A panel was given for a role that is not a panel role (only the judge and the review panel are panels;
    ``details``: ``role``)."""

    code = "models.not_panel"


class PanelUnset(RoutingError):
    code = "models.panel_unset"


class PanelTooSmall(RoutingError):
    code = "models.panel_too_small"


class PanelSingleFamily(RoutingError):
    """A panel whose members do not come from enough distinct model families."""

    code = "models.panel_single_family"


class FamilyConflict(RoutingError):
    """Two roles that must use different model families (e.g. reviewer vs writer) share one."""

    code = "models.same_family"


class FamilyUnknown(RoutingError):
    """A rule says two roles must use different model families, and the family of one of the models is
    unknown (a local or self-hosted model the catalog does not know): the rule cannot be checked, so the
    role is refused. Declaring the model's family in ``~/.orange/models.toml`` (``[[models]]`` with
    ``provider``, ``id`` and ``family``) is the explicit way to allow it. ``details``: ``role``, ``model``,
    ``other_role``, ``other_model``, ``unknown`` (the model whose family is unknown)."""

    code = "models.family_unknown"


class PrivacyModeViolation(RoutingError):
    """A project privacy mode (``[privacy]``, plan §5.18) refuses the provider a role is routed to.
    Base of :class:`LocalOnlyViolation` and :class:`ZdrOnlyViolation`; catch it to handle both."""

    code = "models.privacy_mode"


class ZdrOnlyViolation(PrivacyModeViolation):
    """The project allows only zero-data-retention providers (``[privacy] zdr_only``): local ones, or
    providers the user marked ``zero_data_retention``."""

    code = "models.zdr_only"


class LocalOnlyViolation(PrivacyModeViolation):
    """The project allows only local models (``[privacy] local_models_only``)."""

    code = "models.local_only"


# --- provider resolution (runtime-facing) ---------------------------------------------------------


class ProviderNotConfigured(ModelUnavailable):
    code = "models.provider_not_configured"


class ProviderDisabled(ModelUnavailable):
    code = "models.provider_disabled"


class ProviderKeyMissing(ModelUnavailable):
    code = "models.key_missing"


class ProviderBaseUrlMissing(ModelUnavailable):
    code = "models.base_url_missing"


class ProviderBaseUrlInvalid(ModelUnavailable):
    """The configured base URL is unusable at call time (not http(s), or plain ``http`` to a public
    host while an API key would be sent)."""

    code = "models.provider_base_url_invalid"


# --- provider management ------------------------------------------------------------------------------


class PresetUnknown(ValidationFailed):
    code = "models.preset_unknown"


class InvalidProviderId(ValidationFailed):
    code = "models.invalid_provider_id"


class ReservedProviderId(InvalidProviderId):
    """``local`` names Orange's own local models (optional components); no configured provider may use it."""

    code = "models.reserved_provider_id"


class ProviderExists(ConflictError):
    code = "models.provider_exists"


class ProviderNotFound(NotFoundError):
    code = "models.provider_not_found"


class SelfHostedInvalid(ValidationFailed):
    """A provider cannot be flagged ``self_hosted`` (``details.reason``: ``no_base_url`` / ``kind`` /
    ``vendor_host``)."""

    code = "models.self_hosted_invalid"
