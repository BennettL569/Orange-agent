"""Agent roles (plan §5.7): suggested model tier, permissions, panel and family-diversity rules.

:data:`ROLES` is the single registry other modules consult. Role ids are stable English keys used
in ``[models.roles]`` / ``[models.panels]`` / ``[models.fallbacks]`` and in
:class:`~orange_core.runtime_api.CallAttribution.role`. Labels and descriptions come from the
``models`` locale namespace (``models.role.<id>.name`` / ``.description``).

Sub-roles: a dotted id such as ``explorer.gap`` (one explorer perspective) is accepted everywhere a
role id is; it inherits the spec of its base role (``explorer``) and routing falls back to the base
role's configuration when the sub-role has none (see :mod:`orange_core.models.routing`).

Family rules (enforced by :func:`orange_core.models.routing.check_constraints`):

* ``must_differ_from`` — hard: the reviewer's model family must differ from the writer's.
* ``prefer_differ_from`` — soft (warning): the novelty critic should not share the explorers' family.
* ``needs_panel`` — the judge and the review panel are multi-model panels: at least
  ``panel_min_size`` members from at least ``panel_min_families`` families.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from orange_core.models.errors import RoleUnknown

__all__ = [
    "ROLES",
    "Permission",
    "RoleSpec",
    "Tier",
    "base_role",
    "get_role",
    "is_known_role",
    "llm_roles",
]


class Tier(StrEnum):
    """Suggested model tier (plan §5.7 "建议的模型档位")."""

    STRONG_REASONING = "strong_reasoning"
    MID = "mid"
    CHEAP_LONG_CONTEXT = "cheap_long_context"
    CODING = "coding"
    WRITING = "writing"
    LOCAL_SMALL = "local_small"
    NONE = "none"


class Permission(StrEnum):
    """Permission summary tags (plan §5.7 "权限"); labels ``models.permission.<value>``."""

    ORANGE_TOOLS_ONLY = "orange_tools_only"
    READ_ONLY = "read_only"
    LITERATURE_SEARCH = "literature_search"
    NO_SHELL = "no_shell"
    WRITE_EXPERIMENTS = "write_experiments"
    SANDBOXED = "sandboxed"
    NO_API_KEYS = "no_api_keys"
    NETWORK_ALLOWLIST = "network_allowlist"
    LEDGER_VIA_SCRIPTS = "ledger_via_scripts"
    WRITE_PAPERS = "write_papers"
    TOOL_CALLS = "tool_calls"
    NONE = "none"


class RoleSpec(BaseModel):
    """Static description of one role."""

    model_config = ConfigDict(frozen=True)

    id: str
    tier: Tier
    permissions: tuple[Permission, ...]
    uses_llm: bool = True
    kind: str = "chat"
    """``chat`` (AgentRuntime), ``embedding`` or ``reranking`` (configured separately from chat models)."""
    instances: int = 1
    """How many run in parallel by default (explorers ×3)."""
    needs_panel: bool = False
    panel_min_size: int = 0
    panel_min_families: int = 0
    must_differ_from: tuple[str, ...] = ()
    prefer_differ_from: tuple[str, ...] = ()

    @property
    def name_key(self) -> str:
        return f"models.role.{self.id}.name"

    @property
    def description_key(self) -> str:
        return f"models.role.{self.id}.description"

    @property
    def tier_key(self) -> str:
        return f"models.tier.{self.tier.value}"


P = Permission

_SPECS: tuple[RoleSpec, ...] = (
    RoleSpec(id="orchestrator", tier=Tier.STRONG_REASONING, permissions=(P.ORANGE_TOOLS_ONLY,)),
    RoleSpec(id="direction_clarifier", tier=Tier.STRONG_REASONING, permissions=(P.READ_ONLY,)),
    # answers the chat's approval requests when ``approvals_reviewer = "auto_review"`` (plan D1′,
    # Codex's ``approvals_reviewer``): judges one pending tool call, no tools, falls back to the user
    RoleSpec(id="approval_reviewer", tier=Tier.MID, permissions=(P.READ_ONLY,)),
    RoleSpec(id="explorer", tier=Tier.MID, permissions=(P.READ_ONLY, P.LITERATURE_SEARCH), instances=3),
    RoleSpec(
        id="literature_scout",
        tier=Tier.CHEAP_LONG_CONTEXT,
        permissions=(P.LITERATURE_SEARCH, P.NO_SHELL),
    ),
    RoleSpec(
        id="novelty_critic",
        tier=Tier.STRONG_REASONING,
        permissions=(P.READ_ONLY,),
        prefer_differ_from=("explorer",),
    ),
    RoleSpec(
        id="judge",
        tier=Tier.STRONG_REASONING,
        permissions=(P.READ_ONLY,),
        needs_panel=True,
        panel_min_size=3,
        panel_min_families=2,
    ),
    RoleSpec(id="venue_assessor", tier=Tier.STRONG_REASONING, permissions=(P.READ_ONLY,)),
    RoleSpec(id="experiment_designer", tier=Tier.STRONG_REASONING, permissions=(P.WRITE_EXPERIMENTS,)),
    RoleSpec(
        id="experiment_engineer",
        tier=Tier.CODING,
        permissions=(P.SANDBOXED, P.NO_API_KEYS, P.NETWORK_ALLOWLIST),
    ),
    RoleSpec(id="run_monitor", tier=Tier.NONE, permissions=(P.NONE,), uses_llm=False, kind="none"),
    RoleSpec(id="data_analyst", tier=Tier.CODING, permissions=(P.SANDBOXED, P.LEDGER_VIA_SCRIPTS)),
    RoleSpec(id="writer", tier=Tier.WRITING, permissions=(P.WRITE_PAPERS,)),
    RoleSpec(id="typesetter", tier=Tier.CHEAP_LONG_CONTEXT, permissions=(P.WRITE_PAPERS,)),
    RoleSpec(id="citation_verifier", tier=Tier.CHEAP_LONG_CONTEXT, permissions=(P.TOOL_CALLS,)),
    RoleSpec(
        id="reviewer",
        tier=Tier.STRONG_REASONING,
        permissions=(P.READ_ONLY,),
        must_differ_from=("writer", "section_writer"),
    ),
    # the writing job (docs/dev/WRITING.md part 2): structured outputs only, no tools; what they
    # write passes the deterministic gates before it reaches a file
    RoleSpec(id="outliner", tier=Tier.STRONG_REASONING, permissions=(P.READ_ONLY,)),
    RoleSpec(id="section_writer", tier=Tier.WRITING, permissions=(P.WRITE_PAPERS,)),
    RoleSpec(id="latex_fixer", tier=Tier.CODING, permissions=(P.WRITE_PAPERS,)),
    # the review stage (docs/dev/WRITING.md part 3): read only, structured outputs, never edit the
    # paper; a reviewer of the same family as the writer would share its blind spots
    RoleSpec(
        id="methods_reviewer",
        tier=Tier.STRONG_REASONING,
        permissions=(P.READ_ONLY,),
        must_differ_from=("writer", "section_writer"),
    ),
    RoleSpec(
        id="citation_reviewer",
        tier=Tier.STRONG_REASONING,
        permissions=(P.READ_ONLY,),
        must_differ_from=("writer", "section_writer"),
    ),
    # the review panel (off by default; docs/dev/WRITING.md part 3): several methods reviewers from
    # different families, and one area chair that only groups their items
    RoleSpec(
        id="review_panel",
        tier=Tier.STRONG_REASONING,
        permissions=(P.READ_ONLY,),
        needs_panel=True,
        panel_min_size=2,
        panel_min_families=2,
        must_differ_from=("writer", "section_writer"),
    ),
    RoleSpec(
        id="area_chair",
        tier=Tier.STRONG_REASONING,
        permissions=(P.READ_ONLY,),
        must_differ_from=("writer", "section_writer"),
    ),
    RoleSpec(id="embedder", tier=Tier.LOCAL_SMALL, permissions=(P.NONE,), kind="embedding"),
    RoleSpec(id="reranker", tier=Tier.LOCAL_SMALL, permissions=(P.NONE,), kind="reranking"),
)

#: Role id → spec, in plan §5.7 order.
ROLES: dict[str, RoleSpec] = {spec.id: spec for spec in _SPECS}


def base_role(role_id: str) -> str:
    """``explorer.gap`` → ``explorer``; plain ids are returned unchanged."""
    return role_id.split(".", 1)[0]


def is_known_role(role_id: str) -> bool:
    return base_role(role_id) in ROLES


def get_role(role_id: str) -> RoleSpec:
    """Spec of ``role_id`` (sub-roles inherit their base role); raises
    :class:`~orange_core.models.errors.RoleUnknown`."""
    spec = ROLES.get(base_role(role_id))
    if spec is None:
        raise RoleUnknown(f"unknown role {role_id!r}", details={"role": role_id, "known": list(ROLES)})
    return spec


def llm_roles() -> list[RoleSpec]:
    """Roles that are routed to chat models (excludes ``run_monitor``, ``embedder``, ``reranker``)."""
    return [r for r in ROLES.values() if r.uses_llm and r.kind == "chat"]
