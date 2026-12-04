"""Tool catalog, toolsets, role permissions, labels and the shared output helpers."""

from __future__ import annotations

import dataclasses
import inspect
import logging
from collections.abc import Callable
from pathlib import Path

import pytest
from orange_capabilities import (
    ALL_TOOL_NAMES,
    APPROVAL_TOOL_NAMES,
    READ_ONLY_TOOL_NAMES,
    ROLE_TOOLSETS,
    TOOLS,
    TOOLS_BY_NAME,
    WRITE_ROLES,
    CapabilityServices,
    CapabilityUnavailable,
    ToolNotPermitted,
    ToolServices,
    UnknownRole,
    UnknownTool,
    approval_summary,
    restrict_to_role,
    role_may_use,
    tool_label,
    tools_for_role,
    toolset,
    toolset_for_role,
)
from orange_capabilities._common import PathScrubber, clip, prune, services_of, to_json
from orange_capabilities.testing import tool_context
from orange_capabilities.tools.points import PointPatch
from orange_core.models.roles import ROLES
from orange_core.runtime_api import ToolContext, ToolSpec
from orange_core.workspace import Workspace
from pydantic import BaseModel

EXPECTED = {
    "list_points",
    "get_point",
    "add_point",
    "update_point",
    "request_verification",
    "list_open_questions",
    "search_literature",
    "verify_reference",
    "get_work",
    "search_knowledge",
    "grep_knowledge",
    "list_venue_profiles",
    "get_venue_profile",
    "get_targets",
    "lookup_venue_rank",
    "get_direction",
    "list_jobs",
    "start_exploration",
    "budget_summary",
}

# --- catalog ----------------------------------------------------------------------------------------------


def test_catalog_flags() -> None:
    assert set(ALL_TOOL_NAMES) == EXPECTED and len(TOOLS) == len(EXPECTED)
    assert APPROVAL_TOOL_NAMES == {"update_point", "start_exploration"}
    assert ALL_TOOL_NAMES - READ_ONLY_TOOL_NAMES == {
        "add_point",
        "update_point",
        "request_verification",
        "start_exploration",
    }
    assert all(TOOLS_BY_NAME[n].side_effects for n in APPROVAL_TOOL_NAMES)
    # agents must never answer, cancel or ask inbox questions through a tool
    assert not [n for n in ALL_TOOL_NAMES if any(w in n for w in ("answer", "cancel", "ask"))]
    for info in TOOLS:
        params = list(inspect.signature(info.func).parameters.values())
        assert params[0].name == "ctx", info.name  # ToolContext first, hidden from the model
        assert info.description and len(info.description) < 400


def test_toolset_binds_services_and_respects_flags(services: ToolServices) -> None:
    specs = toolset(services)
    assert {s.name for s in specs} == EXPECTED - {
        "search_knowledge",
        "grep_knowledge",
    }  # kb is None in the fixture
    assert all(isinstance(s, ToolSpec) and s.services is services for s in specs)
    by_name = {s.name: s for s in specs}
    assert by_name["update_point"].requires_approval and by_name["update_point"].side_effects
    assert not by_name["get_point"].requires_approval and not by_name["get_point"].side_effects
    assert {s.name for s in toolset(services, read_only=True)} == READ_ONLY_TOOL_NAMES - {
        "search_knowledge",
        "grep_knowledge",
    }
    assert [s.name for s in toolset(services, names=["get_point", "list_points"])] == [
        "list_points",
        "get_point",
    ]
    with pytest.raises(UnknownTool) as err:
        toolset(services, names=["get_point", "answer_question"])
    assert err.value.details == {"tools": ["answer_question"]}
    bare = ToolServices.wrap(services, literature=None, jobs=None, start_job=None)
    names = {s.name for s in toolset(bare)}
    assert not names & {"search_literature", "verify_reference", "get_work", "list_jobs", "start_exploration"}
    assert {s.name for s in toolset(bare, available_only=False)} == EXPECTED


def test_role_toolsets() -> None:
    assert set(ROLES) <= set(ROLE_TOOLSETS)  # every plan role has an explicit entry
    assert ROLE_TOOLSETS["orchestrator"] == ALL_TOOL_NAMES == ROLE_TOOLSETS["chat"]
    for role, names in ROLE_TOOLSETS.items():
        assert names <= ALL_TOOL_NAMES, role
        if role not in WRITE_ROLES:
            assert names <= READ_ONLY_TOOL_NAMES, f"{role} must be read-only"
    assert ROLE_TOOLSETS["literature_scout"] == {
        "search_literature",
        "verify_reference",
        "get_work",
        "search_knowledge",
        "grep_knowledge",
    }
    assert ROLE_TOOLSETS["writer"] == frozenset() and ROLE_TOOLSETS["experiment_engineer"] == frozenset()
    assert tools_for_role("explorer.gap") == ROLE_TOOLSETS["explorer"]
    with pytest.raises(UnknownRole):
        tools_for_role("hacker")


def test_toolset_for_role(services: ToolServices) -> None:
    scout = toolset_for_role(services, "literature_scout")
    assert {s.name for s in scout} == {"search_literature", "verify_reference", "get_work"}  # no kb here
    assert not any(s.side_effects or s.requires_approval for s in scout)
    chat = {s.name for s in toolset_for_role(services, "chat")}
    assert {"update_point", "start_exploration", "add_point"} <= chat
    assert toolset_for_role(services, "writer") == []


def test_restrict_to_role_enforces_the_matrix(
    services: ToolServices, caplog: pytest.LogCaptureFixture
) -> None:
    """Regression: ROLE_TOOLSETS was documentation only; restrict_to_role is the enforcement point."""
    every = toolset(services)
    with caplog.at_level(logging.WARNING, logger="orange_capabilities.registry"):
        scout = restrict_to_role("literature_scout", every)
    assert [s.name for s in scout] == ["search_literature", "verify_reference", "get_work"]
    assert "update_point" in caplog.text and "literature_scout" in caplog.text
    assert [s.name for s in restrict_to_role("chat", every)] == [s.name for s in every]
    explorer = {s.name for s in restrict_to_role("explorer.gap", every)}  # sub-role -> base role
    assert explorer == ROLE_TOOLSETS["explorer"] - {"search_knowledge", "grep_knowledge"}
    assert restrict_to_role("writer", every) == []
    assert restrict_to_role("no_such_role", every) == []  # fail closed

    def foreign_func(ctx: ToolContext) -> dict:
        return {}

    reader = ToolSpec(name="submit_draft", description="x", func=foreign_func)
    writer = ToolSpec(name="write_file", description="x", func=foreign_func, side_effects=True)
    # a catalog name with side effects is still refused to a read-only role
    disguised = ToolSpec(name="get_point", description="x", func=foreign_func, side_effects=True)
    assert restrict_to_role("judge", [reader, writer, disguised]) == []
    assert restrict_to_role("judge", [reader, writer], allow_foreign=True) == [reader]
    assert restrict_to_role("orchestrator", [reader, writer], allow_foreign=True) == [reader, writer]


async def test_tools_refuse_roles_outside_their_toolset_at_call_time(services: ToolServices) -> None:
    """Regression: nothing enforced ROLE_TOOLSETS when a host skipped restrict_to_role. Every bound
    tool checks the calling role; schemas (signature, docstring, sync / async) are unchanged."""
    specs = {s.name: s for s in toolset(services)}
    for info in TOOLS:
        func = info.spec(services).func
        assert inspect.signature(func) == inspect.signature(info.func), info.name
        assert inspect.getdoc(func) == inspect.getdoc(info.func)
        assert inspect.iscoroutinefunction(func) == inspect.iscoroutinefunction(info.func)
    point = services.points.add_user_point("Idea")
    assert specs["get_point"].func(tool_context(services, role="explorer.gap"), point.id)["id"] == point.id
    for role in ("literature_scout", "writer", "hacker", ""):
        with pytest.raises(ToolNotPermitted) as err:
            specs["get_point"].func(tool_context(services, role=role), point.id)
        assert err.value.details == {"role": role, "tool": "get_point"}
    # side effects need a write role even if a read-only role's set were to list the tool
    with pytest.raises(ToolNotPermitted):
        await specs["start_exploration"].func(tool_context(services, role="explorer"), hours=1)
    with pytest.raises(ToolNotPermitted):
        specs["add_point"].func(tool_context(services, role="judge"), "idea")
    assert services.start_job.calls == []  # type: ignore[union-attr]
    assert [p.id for p in services.points.list()] == [point.id]
    out = await specs["start_exploration"].func(tool_context(services, role="chat"), hours=1)
    assert out["started"] is True
    assert role_may_use("orchestrator", "update_point") and not role_may_use("judge", "update_point")
    assert not role_may_use("chat", "answer_question")


# --- services ---------------------------------------------------------------------------------------------


def test_services_bundle(ws: Workspace, services: ToolServices) -> None:
    assert isinstance(services, CapabilityServices)
    built = ToolServices.for_workspace(ws)
    assert isinstance(built, CapabilityServices)
    assert built.points.ws is ws and built.literature is None and built.kb is None and built.start_job is None
    weights = built.points._profile_for  # composite weights follow the target's tier, as in explore
    assert weights("iclr") == "top" and weights("made-up-venue") == "standard"

    class ExploreLike:  # structural: only the required attributes, no optional ones
        def __init__(self) -> None:
            self.workspace = ws
            self.points = built.points
            self.questions = built.questions
            self.literature = None
            self.venues = built.venues
            self.budget = built.budget

    other = ExploreLike()
    assert isinstance(other, CapabilityServices)

    def hook(kind: str, params: dict) -> str:
        return "J1"

    wrapped = ToolServices.wrap(other, start_job=hook)
    assert wrapped.points is built.points and wrapped.start_job is hook and wrapped.jobs is None
    assert {s.name for s in toolset(other)} >= {
        "list_points",
        "get_targets",
        "get_direction",
        "budget_summary",
    }


def test_services_protocol_is_read_only() -> None:
    """Regression: mutable protocol members are invariant, so ``ExploreServices.literature:
    LiteratureService`` did not conform statically to ``literature: LiteratureService | None``."""
    from orange_core.explore.services import ExploreServices

    members = ("workspace", "points", "questions", "literature", "venues", "budget")
    for name in members:
        assert isinstance(inspect.getattr_static(CapabilityServices, name), property), name
    explore_fields = {f.name for f in dataclasses.fields(ExploreServices)}
    assert set(members) <= explore_fields  # the explore bundle provides every member


def test_tools_without_services_fail_cleanly() -> None:
    from orange_capabilities.tools import points

    with pytest.raises(CapabilityUnavailable):
        points.list_points(ToolContext.model_validate({"attribution": {"role": "chat"}}))
    with pytest.raises(CapabilityUnavailable):
        services_of(tool_context(None))


# --- labels -------------------------------------------------------------------------------------------------


def test_tool_labels_are_localized() -> None:
    for name in ALL_TOOL_NAMES:
        assert tool_label(name, "en") != f"capabilities.tool.{name}"
        assert tool_label(name, "zh-CN") != tool_label(name, "en")
    assert tool_label("search_literature", "zh-CN") == "检索文献"
    assert tool_label("no_such_tool") == "no_such_tool"


def test_approval_summaries(ws: Workspace) -> None:
    patch = {"patch": {"title": "x", "validation": {"mve_plan": "y"}, "risks": None}, "point_id": "P0007"}
    assert (
        approval_summary("update_point", patch, "en") == "Edit research point P0007: title, verification plan"
    )
    assert approval_summary("update_point", patch, "zh-CN") == "修改研究点 P0007：标题、验证方案"
    args = {"hours": 2, "budget": 30, "max_rounds": 5, "depth": "quick"}
    assert (
        approval_summary("start_exploration", args, "en")
        == "Start an exploration window: 2 hours, budget 30, up to 5 rounds, verification depth: quick"
    )
    config = ws.config
    assert approval_summary("start_exploration", {}, "zh-CN", config=config) == (
        f"启动一个自主探索时段：时长 {config.explore.max_hours:g} 小时，预算 {config.budget.explore_window:g} CNY，"
        f"最多 {config.explore.max_rounds} 轮，验证深度：标准"
    )
    assert "default" in approval_summary("start_exploration", {}, "en")
    assert approval_summary("add_point", {"idea": "x"}, "en") == "Run “Add a research point”"
    model_args = {"point_id": "P0001", "patch": PointPatch(hypothesis="h", closest_work=[])}
    assert approval_summary("update_point", model_args, "en") == (
        "Edit research point P0001: hypothesis, closest existing work"
    )
    assert (
        approval_summary("update_point", {"point_id": "P0001", "patch": {}}, "zh-CN")
        == "修改研究点 P0001：无改动"
    )


def test_exploration_approval_grammar(ws: Workspace, configure: Callable[..., None]) -> None:
    """Regression: "up to 1 rounds", "up to default rounds" / "最多 默认 轮" and 3-decimal money."""
    one = {"hours": 1, "budget": 5, "max_rounds": 1, "depth": "deep"}
    assert approval_summary("start_exploration", one, "en") == (
        "Start an exploration window: 1 hour, budget 5, up to 1 round, verification depth: deep"
    )
    assert approval_summary("start_exploration", {}, "en") == (
        "Start an exploration window: default length, default budget, the default number of rounds, "
        "verification depth: default"
    )
    assert approval_summary("start_exploration", {}, "zh-CN") == (
        "启动一个自主探索时段：默认时长，默认预算，默认轮数，验证深度：默认"
    )
    money = {"budget": 1234.5678, "hours": 1.5, "max_rounds": 3}
    assert approval_summary("start_exploration", money, "en", config=ws.config) == (
        "Start an exploration window: 1.5 hours, budget 1,234.57 CNY, up to 3 rounds, "
        "verification depth: standard"
    )
    configure(ws, {"budget": {"currency": "USD"}})
    assert approval_summary("start_exploration", money, "zh-CN", config=ws.config) == (
        "启动一个自主探索时段：时长 1.5 小时，预算 1,234.57 USD，最多 3 轮，验证深度：标准"
    )


def test_exploration_approval_uses_the_tools_coercion(ws: Workspace) -> None:
    """Regression: booleans read "default" in the dialog but ran as 1; strings must read as they run."""
    from orange_capabilities.tools.jobs import INVALID, exploration_args

    flags = {"hours": True, "budget": True, "max_rounds": True, "depth": "fast"}
    assert set(exploration_args(flags).values()) == {INVALID}  # the tool refuses them too
    assert approval_summary("start_exploration", flags, "en", config=ws.config) == (
        "Start an exploration window: invalid length, invalid budget, invalid number of rounds, "
        "verification depth: invalid value"
    )
    texts = {"hours": "2", "budget": "30", "max_rounds": "5", "depth": "quick"}
    assert exploration_args(texts) == {"hours": 2.0, "budget": 30.0, "max_rounds": 5, "depth": "quick"}
    assert exploration_args({"budget": 0.125})["budget"] == 0.13  # spent as shown: whole cents, half up
    assert approval_summary("start_exploration", texts, "en") == (
        "Start an exploration window: 2 hours, budget 30, up to 5 rounds, verification depth: quick"
    )
    out_of_range = {"hours": 1000, "budget": float("inf"), "max_rounds": 99}
    assert approval_summary("start_exploration", out_of_range, "en").startswith(
        "Start an exploration window: invalid length, invalid budget, invalid number of rounds"
    )


# --- output helpers -------------------------------------------------------------------------------------------


def test_clip_prune_and_to_json(tmp_path: Path) -> None:
    assert clip("abcdef", 4) == "abc…" and clip("abc", 4) == "abc" and clip(None) is None
    assert prune({"a": None, "b": "", "c": [], "d": {}, "e": 0, "f": False}) == {"e": 0, "f": False}

    class Model(BaseModel):
        name: str
        tags: set[str]

    scrub = PathScrubber(tmp_path)
    data = {
        "model": Model(name="n" * 50, tags={"b", "a"}),
        "path": tmp_path / "sub" / "file.txt",
        "outside": Path("/etc/passwd"),
        "nested": {"a": {"b": {"c": {"d": 1}}}},
        "items": list(range(100)),
        "nan": float("nan"),
        "text": f"see {tmp_path}/x/y.md and {tmp_path}",
    }
    out = to_json(data, scrub, max_str=20, max_items=8, depth=3)
    assert out["model"] == {"name": "n" * 19 + "…", "tags": ["a", "b"]}
    assert out["path"] == "sub/file.txt" and out["outside"] is None
    assert out["nested"] == {"a": {"b": "…"}}
    assert out["items"] == list(range(8)) and out["nan"] is None
    assert list(to_json({str(i): i for i in range(20)}, max_items=3)) == ["0", "1", "2"]
    assert out["text"] == "see x/y.md and ."


def test_path_scrubber(tmp_path: Path, orange_home: Path) -> None:
    root = tmp_path / "ws"
    root.mkdir()
    scrub = PathScrubber(root)
    assert scrub.relative(root / "a" / "b.md") == "a/b.md"
    assert scrub.relative(root) == "."
    assert scrub.relative(tmp_path / "other.md") is None
    assert scrub.relative("rel/x.md") == "rel/x.md" and scrub.relative("../x.md") is None
    text = f"{root}/a.md {root}2/b.md {orange_home}/config.toml {Path.home()}/secret.txt"
    assert scrub.text(text) == f"a.md {root}2/b.md <orange-home>/config.toml ~/secret.txt"
    # file: URLs are paths too (regression: they were passed through unchanged)
    assert scrub.display("file:///Volumes/Secret Drive/clientX/paper.pdf") == "…/paper.pdf"
    assert scrub.display("FILE:///Volumes/Secret%20Drive/clientX/b.pdf") == "…/b.pdf"
    assert scrub.display(f"file://{root}/papers/a.pdf") == "papers/a.pdf"
    assert scrub.display("file:///C:/Users/x/Desktop/c.pdf") == "…/c.pdf"
    assert scrub.display("file://fileserver/share/clientY/d.pdf") == "…/d.pdf"
    assert scrub.display("file:clientZ/e.pdf") == "…/e.pdf"
    assert scrub.display("https://arxiv.org/abs/1706.03762") == "https://arxiv.org/abs/1706.03762"
    leaked = scrub.safe_text("cannot open file:///Volumes/Secret/clientX/paper.pdf: denied") or ""
    assert "Secret" not in leaked and "clientX" not in leaked and leaked.endswith("…/paper.pdf: denied")
    # directory names with spaces (regression: "/Volumes/My Drive/clientX/x" kept "My Drive/clientX")
    spaced = scrub.safe_text("failed reading /Volumes/My Drive/clientX/secret.txt: denied") or ""
    assert spaced == "failed reading …/secret.txt: denied"
    kept = "see https://arxiv.org/abs/1706.03762 and doi 10.1109/cvpr.2016.90 in notes/a b/c.md"
    assert scrub.safe_text(kept, limit=200) == kept
    safe = scrub.safe_text(f"failed: api_key=abcdef1234567890 in {root}/x.md", limit=200) or ""
    assert "abcdef1234567890" not in safe and safe.endswith("in x.md")
    assert len(scrub.safe_text("word " * 300, limit=50) or "") == 50
