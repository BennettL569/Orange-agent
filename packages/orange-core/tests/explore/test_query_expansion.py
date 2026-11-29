"""The literature scout's search-term expansion in the quick verification (step ``<tag>:terms``).

A point without search queries (added by the user) gets keyword queries from the ``literature_scout``
model before its literature lookup; only those keywords reach the literature services. Runs whose
settings were recorded before the setting existed never take the step (same step sequence on replay)."""

from __future__ import annotations

from typing import Any

import pytest
from orange_core.events import Actor
from orange_core.explore import pipelines
from orange_core.explore.contracts import VerifyParams
from orange_core.explore.demo import build_demo_runtime
from orange_core.explore.pipelines import verify_pipeline
from orange_core.explore.testing import AutoAnswerJobContext, make_demo_services
from orange_core.workspace import Workspace

POINT = {
    "hypothesis": "Voting over 5 samples improves exact match by 2 points on HotpotQA.",
    "method": "Sample 5 chains, majority-vote the answer, compare with greedy decoding.",
    "dataset": "HotpotQA",
}


async def _verify(workspace: Workspace, *, with_queries: bool = False, setting: bool = True) -> tuple[Any, Any, Any]:
    runtime = build_demo_runtime()
    cfg = workspace.config.model_copy(deep=True)
    cfg.literature.query_expansion = setting
    workspace.save_config(cfg)
    s = make_demo_services(workspace, runtime=runtime)
    s.direction.set_text("Multi-hop question answering", expected_revision=0, actor=Actor.user())
    point = s.points.add_user_point("Self-consistency voting for multi-hop questions", **POINT)
    if with_queries:
        prov = point.provenance.model_dump(mode="json")
        prov["search_queries"] = ["self-consistency multi-hop"]
        s.points.update_fields(point.id, {"provenance": prov}, actor=Actor.agent("explorer"), idem="t:q")
    job = s.jobs.create("verify", {"ids": [point.id]}, actor=Actor.user())
    ctx = AutoAnswerJobContext(s, job.id)
    result = await verify_pipeline(ctx, s, VerifyParams(job_id=job.id, point_ids=[point.id]))
    return result, ctx, runtime


def _scout_calls(runtime: Any) -> list[Any]:
    return [c for c in runtime.calls if c.prompt_ref.startswith("literature_scout.search_terms")]


async def test_a_user_point_without_queries_gets_search_terms_first(workspace: Workspace) -> None:
    result, ctx, runtime = await _verify(workspace)
    assert result.outcome == "done"
    calls = _scout_calls(runtime)
    assert len(calls) == 1 and calls[0].role == "literature_scout"
    assert "Self-consistency voting" in calls[0].instructions  # the model sees the card
    terms = [n for n in ctx.steps if n.endswith(":terms")]
    lit = [n for n in ctx.steps if n.endswith(":lit")]
    assert len(terms) == 1 and ctx.steps.index(terms[0]) < ctx.steps.index(lit[0])
    # the scout's keyword queries became the point's own: shown with it, reused by a later verification
    s = make_demo_services(workspace, runtime=runtime)
    point = s.points.all()[0]
    queries = list(point.provenance.search_queries)
    assert queries and all(len(q.split()) <= pipelines.EXPANSION_TERMS for q in queries)
    assert "for" not in " ".join(queries).split()  # keywords: stop words are dropped


async def test_no_expansion_for_points_that_have_queries(workspace: Workspace) -> None:
    _, ctx, runtime = await _verify(workspace, with_queries=True)
    assert _scout_calls(runtime) == [] and not any(n.endswith(":terms") for n in ctx.steps)


async def test_no_expansion_when_the_setting_is_off(workspace: Workspace) -> None:
    _, ctx, runtime = await _verify(workspace, setting=False)
    assert _scout_calls(runtime) == [] and not any(n.endswith(":terms") for n in ctx.steps)


async def test_runs_recorded_before_the_setting_keep_their_step_sequence(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = pipelines.common_settings

    def old_settings(s: Any, depth: Any) -> dict[str, Any]:
        out = dict(original(s, depth))
        out.pop("query_expansion")  # what a run recorded by an older version replays
        return out

    monkeypatch.setattr(pipelines, "common_settings", old_settings)
    _, ctx, runtime = await _verify(workspace)
    assert _scout_calls(runtime) == [] and not any(n.endswith(":terms") for n in ctx.steps)


def test_settings_need_a_routed_literature_scout(workspace: Workspace) -> None:
    s = make_demo_services(workspace)
    assert pipelines.common_settings(s, None)["query_expansion"] is True
    from orange_core.config import AppConfig
    from orange_core.explore.services import build_services

    bare = build_services(workspace, runtime=build_demo_runtime(), app_config=AppConfig(), literature=s.literature)
    assert pipelines.common_settings(bare, None)["query_expansion"] is False


async def test_a_failing_expansion_only_skips_it(workspace: Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    """A routing change since the settings step (or a failed call) leaves the point's lookup to the
    card's own queries; the verification goes on."""
    from orange_core.explore.services import ExploreServices
    from orange_core.models.errors import RoleUnset

    original = ExploreServices.make_call

    def make_call(self: Any, role: str, *args: Any, **kwargs: Any) -> Any:
        if role == "literature_scout":
            raise RoleUnset("no model for literature_scout")
        return original(self, role, *args, **kwargs)

    monkeypatch.setattr(ExploreServices, "make_call", make_call)
    result, ctx, runtime = await _verify(workspace)
    assert result.outcome == "done"
    assert set(result.outcomes.values()) <= {"verified", "inconclusive", "rejected", "below_bar"}
    assert _scout_calls(runtime) == [] and any(n.endswith(":lit") for n in ctx.steps)
