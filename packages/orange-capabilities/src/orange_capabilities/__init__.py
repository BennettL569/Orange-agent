"""Orange tool definitions (framework-agnostic), wrapped into agent capabilities by orange-runtime.

Tools are :class:`orange_core.runtime_api.ToolSpec`\\ s over the domain services of one workspace
(plan §3, §5.7, R8)::

    from orange_capabilities import ToolServices, toolset, toolset_for_role

    services = ToolServices.wrap(explore_services, start_job=start_job)   # or ToolServices.for_workspace(ws, ...)
    chat_tools = toolset(services)                                         # foreground chat (orchestrator)
    scout_tools = toolset_for_role(services, "literature_scout")          # read-only subset

Every tool takes ``ctx: ToolContext`` first (hidden from the model; ``ctx.services`` is the bundle)
and returns a compact JSON-safe ``dict``. ``update_point`` and ``start_exploration`` require the
user's approval; there is no tool to answer inbox questions. Each tool refuses agent roles that may
not use it (``ROLE_TOOLSETS``, checked on ``ctx.attribution.role`` at call time).
"""

from __future__ import annotations

from orange_capabilities.errors import (
    CapabilityUnavailable,
    ReferenceNotVerified,
    ToolNotPermitted,
    UnknownRole,
    UnknownTool,
)
from orange_capabilities.labels import approval_summary, tool_label
from orange_capabilities.registry import (
    ALL_TOOL_NAMES,
    APPROVAL_TOOL_NAMES,
    CHAT_ROLE,
    READ_ONLY_TOOL_NAMES,
    ROLE_TOOLSETS,
    TOOLS,
    TOOLS_BY_NAME,
    WRITE_ROLES,
    ToolInfo,
    restrict_to_role,
    role_may_use,
    tools_for_role,
    toolset,
    toolset_for_role,
)
from orange_capabilities.services import (
    OPTIONAL_SERVICES,
    CapabilityServices,
    DirectionReader,
    JobReader,
    StartJob,
    ToolServices,
)

__version__ = "0.1.0"

__all__ = [
    "ALL_TOOL_NAMES",
    "APPROVAL_TOOL_NAMES",
    "CHAT_ROLE",
    "OPTIONAL_SERVICES",
    "READ_ONLY_TOOL_NAMES",
    "ROLE_TOOLSETS",
    "TOOLS",
    "TOOLS_BY_NAME",
    "WRITE_ROLES",
    "CapabilityServices",
    "CapabilityUnavailable",
    "DirectionReader",
    "JobReader",
    "ReferenceNotVerified",
    "StartJob",
    "ToolInfo",
    "ToolNotPermitted",
    "ToolServices",
    "UnknownRole",
    "UnknownTool",
    "__version__",
    "approval_summary",
    "restrict_to_role",
    "role_may_use",
    "tool_label",
    "tools_for_role",
    "toolset",
    "toolset_for_role",
]
