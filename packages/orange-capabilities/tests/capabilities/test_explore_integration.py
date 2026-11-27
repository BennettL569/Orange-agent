"""The toolset over the explore engine's real service bundle (``ExploreServices``): structural
compatibility, real ``DirectionService`` / ``JobService`` behind get_direction / list_jobs /
start_exploration. Skipped while orange_core.explore.services does not exist yet."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from orange_capabilities import CapabilityServices, ToolServices, toolset
from orange_capabilities.testing import assert_json_safe, tool_context
from orange_capabilities.tools import jobs as job_tools
from orange_core.config import AppConfig
from orange_core.events import Actor
from orange_core.literature import LiteratureService
from orange_core.testing import FakeRuntime
from orange_core.workspace import Workspace

explore_services = pytest.importorskip("orange_core.explore.services")


@pytest.fixture
def explore(ws: Workspace, literature: LiteratureService) -> Any:
    return explore_services.build_services(
        ws, runtime=FakeRuntime(), app_config=AppConfig(), literature=literature
    )


def test_explore_services_satisfy_the_protocol(explore: Any) -> None:
    assert isinstance(explore, CapabilityServices)
    names = {s.name for s in toolset(explore)}
    assert {"list_points", "get_direction", "list_jobs", "budget_summary", "search_literature"} <= names
    assert "start_exploration" not in names  # the host adds start_job
    assert "search_knowledge" not in names  # no knowledge base configured


async def test_direction_and_jobs_through_the_real_services(explore: Any, tmp_path: Path) -> None:
    ctx = tool_context(explore)
    empty = job_tools.get_direction(ctx)
    assert empty["empty"] is True and empty["source"] == "service"
    explore.direction.set_text(
        "Physics-informed graph networks for crack propagation.", expected_revision=0, actor=Actor.user()
    )
    view = job_tools.get_direction(ctx)
    assert_json_safe(view, tmp_path)
    assert view["text"].startswith("Physics-informed") and view["revision"] == 1 and view["empty"] is False

    def start_job(kind: str, params: dict[str, Any]) -> Any:
        return explore.jobs.create(kind, params, actor=Actor.user("chat"))

    host = tool_context(ToolServices.wrap(explore, start_job=start_job))
    started = await job_tools.start_exploration(host, hours=1.5, max_rounds=3)
    assert started["started"] is True and started["job_id"].startswith("J")
    listed = job_tools.list_jobs(host)
    assert_json_safe(listed, tmp_path)
    assert listed["items"][0]["id"] == started["job_id"] and listed["items"][0]["kind"] == "explore"
    assert listed["items"][0]["params"] == {"hours": 1.5, "max_rounds": 3}
    assert listed["active"] == [started["job_id"]]
    again = await job_tools.start_exploration(host)
    assert again["started"] is False and again["reason"] == "already_running"
