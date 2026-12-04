"""Errors raised by Orange tools (codes ``capability.*``, messages ``errors.capability.*``).

Inside an agent run every exception a tool raises is turned into a bounded, redacted retry message
for the model by the runtime's tool adapter (``orange_runtime.tools``); hosts that call the tool
functions directly get these :class:`~orange_core.errors.OrangeError` subclasses.
"""

from __future__ import annotations

from orange_core.errors import OrangeError, PermissionDenied, ValidationFailed

__all__ = [
    "CapabilityUnavailable",
    "ReferenceNotVerified",
    "ToolDeniedByPolicy",
    "ToolNotPermitted",
    "UnknownPermissionTarget",
    "UnknownRole",
    "UnknownTool",
]


class CapabilityUnavailable(OrangeError):
    """The service a tool needs is not configured for this workspace (``details.service``)."""

    code = "capability.unavailable"
    http_status = 503


class ToolNotPermitted(PermissionDenied):
    """The calling agent role may not use this tool (``ROLE_TOOLSETS``; ``details.role``, ``details.tool``)."""

    code = "capability.not_permitted"


class UnknownRole(ValidationFailed):
    """No tool permissions are defined for this agent role (``details.role``)."""

    code = "capability.unknown_role"


class UnknownTool(ValidationFailed):
    """A requested tool name does not exist (``details.tools``)."""

    code = "capability.unknown_tool"


class ReferenceNotVerified(ValidationFailed):
    """A cited work could not be verified against the literature services (``details.key``, ``details.issues``)."""

    code = "capability.reference_not_verified"


class ToolDeniedByPolicy(ToolNotPermitted):
    """The permission settings (``[permissions]``) deny this call (``details.tool``, ``details.resource``,
    ``details.reason = "policy"``)."""

    code = "capability.denied_by_policy"


class UnknownPermissionTarget(ValidationFailed):
    """A permission rule names a tool or tool group that does not exist (``details.tools``)."""

    code = "permissions.unknown_tool"
