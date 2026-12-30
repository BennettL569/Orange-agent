"""What every background agent call is told about the project (plan §5.1, §5.8).

:class:`AgentContextRuntime` is an :class:`~orange_core.runtime_api.AgentRuntime` decorator that
:func:`orange_core.explore.services.build_services` puts under the budget meter, so every call of the
background pipelines (explore, verification, venue fit, writing, reviewing) gets:

* the **project briefing** (``ORANGE.md`` and ``~/.orange/memory``, :func:`orange_core.briefing.project_briefing`)
  — except the simulated external reviewers (stage ``review_external``), who must read the paper as an
  outsider would;
* the **skills** of its stage (:func:`orange_core.skills.stages.select_skills`): inlined, or offered
  through the ``load_skill`` tool.

Both are appended to ``AgentCall.instructions`` and recorded in ``AgentCall.metadata`` and in the
result's ``AgentResult.metadata`` (``briefing``: sources and hash; ``skills``: name, layer, hash, how;
``added_tools``: the names of the tools added to the call, i.e. ``load_skill``). The meter above copies
them into the call's ``budget.charged`` event (``context``; the added tools into ``params.tools``, which
lists every tool the model was offered), so the event log shows which briefing and which skill versions
went into every card and section. Reading them never
fails a call: a problem is logged and the call goes on without them.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, TypeVar

from orange_core.runtime_api import AgentCall, AgentResult, AgentRuntime

if TYPE_CHECKING:
    from orange_core.workspace import Workspace

__all__ = ["NO_BRIEFING_STAGES", "AgentContextRuntime"]

log = logging.getLogger(__name__)

T = TypeVar("T")

#: Stages whose agents do not get the project briefing.
NO_BRIEFING_STAGES = frozenset({"review_external"})


class AgentContextRuntime:
    """See the module docstring. ``briefing`` / ``skills``: turn either part off (tests, tools).
    ``offer_skills=False``: only the inlined skills, no ``load_skill`` tool and no list of what it reads."""

    def __init__(
        self,
        inner: AgentRuntime,
        workspace: Workspace,
        *,
        briefing: bool = True,
        skills: bool = True,
        offer_skills: bool = True,
    ) -> None:
        self.inner = inner
        self.workspace = workspace
        self.briefing = briefing
        self.skills = skills
        self.offer_skills = offer_skills

    def describe(self) -> dict[str, Any]:
        return self.inner.describe()

    def __getattr__(self, name: str) -> Any:
        # transparent for everything else the wrapped runtime offers (e.g. a demo provider's trace)
        if name.startswith("__") or name == "inner":
            raise AttributeError(name)
        return getattr(self.inner, name)

    def _context(self, call: AgentCall[Any]) -> tuple[str, list[Any], dict[str, Any]]:
        from orange_core.briefing import project_briefing
        from orange_core.skills.stages import load_skill_tool, select_skills

        stage = call.attribution.stage
        sections: list[str] = []
        tools: list[Any] = []
        metadata: dict[str, Any] = {}
        if self.briefing and stage not in NO_BRIEFING_STAGES:
            try:
                brief = project_briefing(self.workspace)
            except Exception as exc:
                log.warning("cannot read the project briefing: %s", exc)
            else:
                if brief.text:
                    sections.append(brief.text)
                    metadata["briefing"] = {"sources": brief.sources, "sha256": brief.sha256}
        if self.skills and not any(t.name == "load_skill" for t in call.tools):
            try:
                selection = select_skills(self.workspace, stage, call.output_language)
            except Exception as exc:
                log.warning("cannot choose the skills of stage %s: %s", stage, exc)
            else:
                if not self.offer_skills:
                    selection.offered = []
                text = selection.instructions()
                if text:
                    sections.append(text)
                    metadata["skills"] = selection.provenance()
                    tool = load_skill_tool(selection)
                    if tool is not None:
                        tools.append(tool)
        return "\n\n".join(sections), tools, metadata

    def prepare(self, call: AgentCall[T]) -> tuple[AgentCall[T], dict[str, Any]]:
        """The call as it is sent, and what was added to it (also used to estimate a call's cost)."""
        extra, tools, metadata = self._context(call)
        if extra:
            call = call.model_copy(
                update={
                    "instructions": f"{call.instructions.rstrip()}\n\n{extra}",
                    "tools": [*call.tools, *tools],
                    "metadata": {**call.metadata, **metadata},
                }
            )
            if tools:
                metadata = {**metadata, "added_tools": sorted(t.name for t in tools)}
        return call, metadata

    async def run(self, call: AgentCall[T]) -> AgentResult[T]:
        call, metadata = await asyncio.to_thread(self.prepare, call)
        result = await self.inner.run(call)
        if metadata:  # provenance for the ledger (the meter sees the result, not this call)
            result = result.model_copy(update={"metadata": {**result.metadata, **metadata}})
        return result
