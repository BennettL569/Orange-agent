"""What the tools need from their host: the :class:`CapabilityServices` bundle.

Tools receive the bundle as ``ToolContext.services`` (``ToolSpec.services`` is forwarded by the
runtime). It is a *structural* protocol so the explore engine's ``orange_core.explore.services.
ExploreServices`` can be passed as it is; :class:`ToolServices` is a ready-made implementation for
hosts that build one themselves (``ToolServices.for_workspace``) or want to add the host-only
``start_job`` hook to an existing bundle (``ToolServices.wrap``).

Required attributes (``CapabilityServices``):

* ``workspace`` — the open :class:`~orange_core.workspace.Workspace`;
* ``points`` — :class:`~orange_core.points.PointService`;
* ``questions`` — :class:`~orange_core.questions.QuestionService`;
* ``literature`` — :class:`~orange_core.literature.LiteratureService` (may be ``None``: the literature
  tools are then left out);
* ``venues`` — :class:`~orange_core.venues.loader.VenueRegistry`;
* ``budget`` — :class:`~orange_core.budget.BudgetService`.

Optional attributes, read with ``getattr(services, name, None)`` (missing = ``None``; the tools that
need them are left out of :func:`~orange_capabilities.toolset`):

* ``kb`` — :class:`~orange_core.kb.KnowledgeBase`;
* ``direction`` — anything with ``get()`` returning the direction view (``DirectionService``);
* ``jobs`` — anything with ``list(kind=None, state=None)`` / ``running(kind=None)`` returning
  :class:`~orange_core.jobs.JobInfo` (``JobService``);
* ``start_job`` — ``start_job(kind, params) -> JobInfo | str`` (sync or async), supplied by the
  host (orange-server starts the durable workflow). Only ``start_exploration`` uses it.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, fields
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from orange_core.jobs import JobInfo

if TYPE_CHECKING:
    from orange_core.budget import BudgetService
    from orange_core.kb.service import KnowledgeBase
    from orange_core.literature import LiteratureService
    from orange_core.points import PointService
    from orange_core.questions import QuestionService
    from orange_core.venues.loader import VenueRegistry
    from orange_core.workspace import Workspace

__all__ = [
    "OPTIONAL_SERVICES",
    "CapabilityServices",
    "DirectionReader",
    "JobReader",
    "StartJob",
    "ToolServices",
]

#: Attributes tools read with ``getattr(..., None)``; a bundle may omit them.
OPTIONAL_SERVICES: tuple[str, ...] = ("kb", "direction", "jobs", "start_job")


class DirectionReader(Protocol):
    def get(self) -> Any:
        """The current direction view (text, revision, checklist, kind, subdirections)."""
        ...


class JobReader(Protocol):
    def list(self, kind: Any = None, state: Any = None) -> list[JobInfo]: ...

    def running(self, kind: Any = None) -> list[JobInfo]: ...


class StartJob(Protocol):
    def __call__(self, kind: str, params: dict[str, Any]) -> JobInfo | str | Awaitable[JobInfo | str]:
        """Create and start a durable job; returns its :class:`JobInfo` (or just its id)."""
        ...


@runtime_checkable
class CapabilityServices(Protocol):
    """Structural type of ``ToolContext.services`` (see the module docstring).

    Members are read-only properties: read-only protocol members are covariant, so a bundle whose
    ``literature`` is a plain ``LiteratureService`` attribute (``ExploreServices``) conforms as well
    as one where it may be ``None`` (:class:`ToolServices`). Tools never assign to the bundle."""

    @property
    def workspace(self) -> Workspace: ...

    @property
    def points(self) -> PointService: ...

    @property
    def questions(self) -> QuestionService: ...

    @property
    def literature(self) -> LiteratureService | None: ...

    @property
    def venues(self) -> VenueRegistry: ...

    @property
    def budget(self) -> BudgetService: ...


@dataclass
class ToolServices:
    """A plain :class:`CapabilityServices` implementation."""

    workspace: Workspace
    points: PointService
    questions: QuestionService
    venues: VenueRegistry
    budget: BudgetService
    literature: LiteratureService | None = None
    kb: KnowledgeBase | None = None
    direction: DirectionReader | None = None
    jobs: JobReader | None = None
    start_job: StartJob | None = None

    @classmethod
    def for_workspace(
        cls,
        workspace: Workspace,
        *,
        literature: LiteratureService | None = None,
        kb: KnowledgeBase | None = None,
        direction: DirectionReader | None = None,
        jobs: JobReader | None = None,
        start_job: StartJob | None = None,
        venues: VenueRegistry | None = None,
    ) -> ToolServices:
        """Build the domain services of ``workspace`` (point, question, budget services and the venue
        registry); literature, knowledge base, direction, jobs and ``start_job`` are passed in.

        Hosts that already have the explore engine's bundle should prefer
        ``ToolServices.wrap(explore_services, start_job=...)``: its point service weighs composite
        scores by each target's tier, as the pipelines do. Here the same tier weighting is used when
        ``orange_core.explore.services.tier_weight_profile`` is available, else every target uses the
        standard weights."""
        from orange_core.budget import BudgetService
        from orange_core.points import PointService
        from orange_core.questions import QuestionService
        from orange_core.venues.loader import VenueRegistry

        registry = venues if venues is not None else VenueRegistry.for_workspace(workspace)
        return cls(
            workspace=workspace,
            points=PointService(workspace, profile_for=_tier_profiles(registry)),
            questions=QuestionService(workspace),
            venues=registry,
            budget=BudgetService(workspace),
            literature=literature,
            kb=kb,
            direction=direction,
            jobs=jobs,
            start_job=start_job,
        )

    @classmethod
    def wrap(cls, services: Any, **overrides: Any) -> ToolServices:
        """Copy the attributes of another bundle (e.g. ``ExploreServices``) and apply ``overrides``
        (typically ``start_job=...``). Missing optional attributes become ``None``."""
        values: dict[str, Any] = {f.name: getattr(services, f.name, None) for f in fields(cls)}
        values.update(overrides)
        return cls(**values)


def _tier_profiles(registry: VenueRegistry) -> Callable[[str], str] | None:
    """``profile_for`` of :class:`~orange_core.points.PointService`: target id -> weight profile."""
    try:
        from orange_core.explore.services import tier_weight_profile
    except ImportError:  # pragma: no cover - explore engine not installed
        return None
    cache: dict[str, str] = {}

    def profile_for(target_id: str) -> str:
        if target_id not in cache:
            try:
                profile = registry.get(target_id)
            except Exception:  # unknown target or broken profile: standard weights
                cache[target_id] = "standard"
            else:
                cache[target_id] = tier_weight_profile(profile.systems, profile.id)
        return cache[target_id]

    return profile_for
