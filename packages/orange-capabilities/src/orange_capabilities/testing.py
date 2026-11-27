"""Test helpers for code that uses Orange tools (no network, no LLM).

* :func:`tool_context` — a :class:`~orange_core.runtime_api.ToolContext` for calling a tool function
  directly;
* :class:`JobStore` / :class:`StartJobRecorder` / :class:`DirectionStub` — in-memory stand-ins for the
  ``jobs`` / ``start_job`` / ``direction`` members of a services bundle;
* :func:`assert_json_safe` — a tool result is plain JSON and leaks none of the given absolute paths.
"""

from __future__ import annotations

import itertools
import json
from pathlib import Path
from typing import Any

from orange_core.jobs import JobInfo, JobKind, JobState
from orange_core.runtime_api import CallAttribution, ToolContext

__all__ = ["DirectionStub", "JobStore", "StartJobRecorder", "assert_json_safe", "tool_context"]

_ACTIVE = {JobState.PENDING, JobState.RUNNING, JobState.WAITING_INPUT, JobState.PAUSED}


def tool_context(services: Any, role: str = "chat", **attribution: Any) -> ToolContext:
    return ToolContext(attribution=CallAttribution(role=role, **attribution), services=services)


def assert_json_safe(result: Any, *roots: str | Path) -> str:
    """Assert ``result`` serialises as strict JSON and contains none of ``roots`` (absolute paths,
    also in their resolved form); returns the JSON text."""
    dump = json.dumps(result, ensure_ascii=False, allow_nan=False)
    for root in roots:
        for variant in {str(root), str(Path(root).resolve())}:
            if variant in dump:
                raise AssertionError(f"absolute path {variant} leaked into a tool result: {dump[:500]}")
    return dump


class DirectionStub:
    """``direction`` member returning a fixed view (any object or mapping with ``text``)."""

    def __init__(self, view: Any) -> None:
        self.view = view

    def get(self) -> Any:
        return self.view


class JobStore:
    """``jobs`` member shaped like the explore engine's ``JobService`` (list / running / get)."""

    def __init__(self, workspace_id: str = "ws_test") -> None:
        self.workspace_id = workspace_id
        self.jobs: list[JobInfo] = []
        self._ids = itertools.count(1)

    def add(self, kind: JobKind | str, state: JobState | str = JobState.PENDING, **fields: Any) -> JobInfo:
        info = JobInfo(
            id=f"J{next(self._ids):04d}",
            kind=JobKind(kind),
            workspace_id=self.workspace_id,
            state=JobState(state),
            **fields,
        )
        self.jobs.append(info)
        return info

    def get(self, job_id: str) -> JobInfo:
        return next(j for j in self.jobs if j.id == job_id)

    def list(self, kind: Any = None, state: Any = None) -> list[JobInfo]:
        return [
            j
            for j in self.jobs
            if (kind is None or j.kind == JobKind(kind)) and (state is None or j.state == JobState(state))
        ]

    def running(self, kind: Any = None) -> list[JobInfo]:
        return [j for j in self.list(kind) if j.state in _ACTIVE]


class StartJobRecorder:
    """Async ``start_job(kind, params)`` hook: records the call and adds a running job to ``store``."""

    def __init__(self, store: JobStore) -> None:
        self.store = store
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, kind: str, params: dict[str, Any]) -> JobInfo:
        self.calls.append((kind, dict(params)))
        return self.store.add(kind, JobState.RUNNING, params=dict(params))
