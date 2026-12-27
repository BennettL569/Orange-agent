"""The retrieval language in the exploration pipelines (plan §5.13): query-writing calls, the
verify expansion and the recorded settings step. Demo runtime + fake literature service only."""

from __future__ import annotations

from typing import Any

import pytest
from orange_core.events import Actor
from orange_core.explore import demo, pipelines
from orange_core.explore.contracts import ScanParams, VerifyParams
from orange_core.explore.demo import build_demo_runtime
from orange_core.explore.pipelines import scan_pipeline, verify_pipeline
from orange_core.explore.schemas import ExplorerCard, ExplorerCards
from orange_core.explore.services import query_output_fields
from orange_core.explore.testing import RecordingJobContext, make_demo_services
from orange_core.literature.queries import contains_cjk
from orange_core.literature.testing import FakeLiteratureService
from orange_core.prompts import language_instruction
from orange_core.runtime_api import CallAttribution
from orange_core.workspace import Workspace

CARD = {
    "title": "基于 Transformer 的检索增强生成",
    "hypothesis": "对比学习能提升检索质量，在 HotpotQA 上 exact match 提升 2 个点。",
    "method": "用 contrastive learning 微调 dense encoder，与 greedy decoding 比较。",
    "dataset": "HotpotQA",
}


def _zh(workspace: Workspace) -> Workspace:
    cfg = workspace.config.model_copy(deep=True)
    cfg.locale.agent_language = "zh-CN"
    cfg.locale.ui_locale = "zh-CN"
    workspace.save_config(cfg)
    return workspace


def test_query_output_fields_walks_nested_models() -> None:
    assert query_output_fields(ExplorerCard) == ("search_queries",)
    assert query_output_fields(ExplorerCards) == ("cards.search_queries",)


def test_search_terms_call_writes_english_in_a_zh_workspace(workspace: Workspace) -> None:
    s = make_demo_services(_zh(workspace))
    assert s.retrieval_language == "en"
    call = pipelines.search_terms_call(s, CARD)
    assert call.output_language == "en"
    assert language_instruction("en") in call.instructions
    assert "Simplified Chinese" not in call.instructions


def test_explorer_cards_carry_the_retrieval_instruction(workspace: Workspace) -> None:
    s = make_demo_services(_zh(workspace))
    att = CallAttribution(role="explorer.gap", stage="explore")
    vars_ = {k: "x" for k in s.prompts.get("explorer.gap").variables}
    call = s.make_call(
        "explorer.gap", "explorer.gap", vars_, ExplorerCards, attribution=att, retrieval_language="en"
    )
    assert call.output_language == "zh-CN"  # the card itself stays in the agent language
    assert "Exception to the output language" in call.instructions
    assert "`cards.search_queries`" in call.instructions
    assert "English" in call.instructions


def test_en_workspace_instructions_are_byte_identical(workspace: Workspace) -> None:
    s = make_demo_services(workspace)  # en
    att = CallAttribution(role="explorer.gap", stage="explore")
    vars_ = {k: "x" for k in s.prompts.get("explorer.gap").variables}
    call = s.make_call(
        "explorer.gap", "explorer.gap", vars_, ExplorerCards, attribution=att, retrieval_language="en"
    )
    rendered = s.prompts.render("explorer.gap", **vars_)
    assert call.instructions == rendered.text.rstrip() + "\n\n" + language_instruction("en")
    terms = pipelines.search_terms_call(s, CARD)
    terms_rendered = s.prompts.render("literature_scout.search_terms", card=pipelines.card_text(CARD))
    assert terms.instructions == terms_rendered.text.rstrip() + "\n\n" + language_instruction("en")


async def test_a_zh_verify_job_expands_chinese_queries_and_sends_no_cjk(workspace: Workspace) -> None:
    workspace = _zh(workspace)
    runtime = build_demo_runtime()
    svc = FakeLiteratureService()
    s = make_demo_services(workspace, runtime=runtime, literature=svc)
    s.direction.set_text("多跳问答", expected_revision=0, actor=Actor.user())
    point = s.points.add_user_point(
        CARD["title"], hypothesis=CARD["hypothesis"], method=CARD["method"], dataset=CARD["dataset"]
    )
    prov = point.provenance.model_dump(mode="json")
    prov["search_queries"] = ["检索增强生成", "对比学习"]  # only Chinese queries
    s.points.update_fields(point.id, {"provenance": prov}, actor=Actor.agent("explorer"), idem="t:q")
    job = s.jobs.create("verify", {"ids": [point.id]}, actor=Actor.user())
    ctx = RecordingJobContext(s, job.id)
    result = await verify_pipeline(ctx, s, VerifyParams(job_id=job.id, point_ids=[point.id]))
    assert result.outcome == "done"
    # the point had queries, but none in the retrieval language: the scout step runs anyway
    assert any(n.endswith(":terms") for n in ctx.steps)
    settings = next(v for kind, n, v in ctx.records if kind == "step" and n == "verify:settings")
    assert settings["retrieval_language"] == "en"
    sent = [q for source in svc.corpus_sources.values() for q in source.queries]
    assert sent
    assert not any(contains_cjk(q) for q in sent), sent


async def test_a_zh_verify_job_with_five_chinese_queries_keeps_the_expanded_english(
    workspace: Workspace,
) -> None:
    workspace = _zh(workspace)
    runtime = build_demo_runtime()
    svc = FakeLiteratureService()
    s = make_demo_services(workspace, runtime=runtime, literature=svc)
    s.direction.set_text("多跳问答", expected_revision=0, actor=Actor.user())
    point = s.points.add_user_point(
        CARD["title"], hypothesis=CARD["hypothesis"], method=CARD["method"], dataset=CARD["dataset"]
    )
    prov = point.provenance.model_dump(mode="json")
    # 5 Chinese queries: slicing before filtering would keep only these and drop the expanded English
    prov["search_queries"] = ["检索增强生成", "对比学习", "多跳问答", "知识蒸馏", "低资源语言"]
    s.points.update_fields(point.id, {"provenance": prov}, actor=Actor.agent("explorer"), idem="t:q")
    job = s.jobs.create("verify", {"ids": [point.id]}, actor=Actor.user())
    ctx = RecordingJobContext(s, job.id)
    result = await verify_pipeline(ctx, s, VerifyParams(job_id=job.id, point_ids=[point.id]))
    assert result.outcome == "done"
    assert any(n.endswith(":terms") for n in ctx.steps)
    sent = [q for source in svc.corpus_sources.values() for q in source.queries]
    assert sent
    assert not any(contains_cjk(q) for q in sent), sent
    # the scout's expanded English query survives (it was sliced away before the fix)
    assert "contrastive learning dense encoder" in sent, sent


def test_verify_queries_filters_before_slicing_only_for_english() -> None:
    card = {
        "queries": [
            "检索增强", "对比学习", "多跳问答", "蒸馏", "低资源",
            "retrieval augmentation", "contrastive learning",
        ]
    }
    en = pipelines.verify_queries(card, language="en")
    assert "retrieval augmentation" in en
    assert "contrastive learning" in en
    assert not any(contains_cjk(q) for q in en)
    # language=None: byte-identical to base — the first 4 own queries, no filter
    none = pipelines.verify_queries(card)
    assert none[:4] == ["检索增强", "对比学习", "多跳问答", "蒸馏"]


async def test_runs_recorded_before_the_retrieval_language_keep_their_steps(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = _zh(workspace)
    original = pipelines.common_settings

    def old_settings(s: Any, depth: Any) -> dict[str, Any]:
        out = dict(original(s, depth))
        out.pop("retrieval_language")  # what a run recorded by an older version replays
        return out

    monkeypatch.setattr(pipelines, "common_settings", old_settings)
    runtime = build_demo_runtime()
    svc = FakeLiteratureService()
    s = make_demo_services(workspace, runtime=runtime, literature=svc)
    s.direction.set_text("多跳问答", expected_revision=0, actor=Actor.user())
    point = s.points.add_user_point(
        CARD["title"], hypothesis=CARD["hypothesis"], method=CARD["method"], dataset=CARD["dataset"]
    )
    prov = point.provenance.model_dump(mode="json")
    prov["search_queries"] = ["检索增强生成", "对比学习"]
    s.points.update_fields(point.id, {"provenance": prov}, actor=Actor.agent("explorer"), idem="t:q")
    job = s.jobs.create("verify", {"ids": [point.id]}, actor=Actor.user())
    ctx = RecordingJobContext(s, job.id)
    result = await verify_pipeline(ctx, s, VerifyParams(job_id=job.id, point_ids=[point.id]))
    assert result.outcome == "done"
    assert not any(n.endswith(":terms") for n in ctx.steps)  # the old condition: queries exist
    scout = [c for c in runtime.calls if c.prompt_ref.startswith("literature_scout.search_terms")]
    assert scout == []


def test_expansion_queries_falls_back_to_cjk_but_filters_mixed() -> None:
    # nothing English survives: fall back to the CJK terms rather than search with nothing
    assert pipelines.expansion_queries({"queries": ["检索增强"]}, language="en") == ["检索增强"]
    # English term inside Chinese text is kept, the CJK term dropped
    assert pipelines.expansion_queries({"queries": ["retrieval 检索"]}, language="en") == ["retrieval"]


def test_demo_search_terms_returns_latin_keywords_for_a_chinese_card(workspace: Workspace) -> None:
    s = make_demo_services(_zh(workspace))
    call = pipelines.search_terms_call(s, CARD)  # a Chinese card with English technical terms
    assert call.output_language == "en"
    out = demo._search_terms(call)
    assert out["queries"]
    assert not any(contains_cjk(q) for q in out["queries"]), out
    assert any("Transformer" in q for q in out["queries"])


async def test_a_zh_direction_scan_runs_the_scout_and_sends_no_cjk(workspace: Workspace) -> None:
    workspace = _zh(workspace)
    runtime = build_demo_runtime()
    svc = FakeLiteratureService()
    s = make_demo_services(workspace, runtime=runtime, literature=svc)
    s.direction.set_text("面向低资源语言的检索增强生成方法", expected_revision=0, actor=Actor.user())
    job = s.jobs.create("scan", {}, actor=Actor.user())
    ctx = RecordingJobContext(s, job.id)
    result = await scan_pipeline(ctx, s, ScanParams(job_id=job.id))
    assert result.outcome == "done"
    assert "scan:terms" in ctx.steps  # the all-Chinese direction triggers the scout step
    sent = [q for source in svc.corpus_sources.values() for q in source.queries]
    assert sent
    assert not any(contains_cjk(q) for q in sent), sent


@pytest.mark.parametrize(
    ("text", "asks"),
    [
        # English data-set names in a Chinese direction do not describe its topic
        ("标签延迟条件下的数据流概念漂移检测。数据：Electricity、INSECTS、Airlines 和合成流 SEA、Agrawal。", True),
        ("Concept drift detection in data streams with delayed labels（标签延迟）.", False),
    ],
)
async def test_a_mainly_chinese_direction_asks_the_scout(workspace: Workspace, text: str, asks: bool) -> None:
    workspace = _zh(workspace)
    svc = FakeLiteratureService()
    s = make_demo_services(workspace, runtime=build_demo_runtime(), literature=svc)
    s.direction.set_text(text, expected_revision=0, actor=Actor.user())
    job = s.jobs.create("scan", {}, actor=Actor.user())
    ctx = RecordingJobContext(s, job.id)
    assert (await scan_pipeline(ctx, s, ScanParams(job_id=job.id))).outcome == "done"
    assert ("scan:terms" in ctx.steps) is asks
    sent = [q for source in svc.corpus_sources.values() for q in source.queries]
    assert sent and not any(contains_cjk(q) for q in sent), sent


async def test_a_zh_direction_scan_survives_a_failing_scout(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orange_core.explore.services import ExploreServices
    from orange_core.models.errors import RoleUnset

    workspace = _zh(workspace)
    runtime = build_demo_runtime()
    svc = FakeLiteratureService()
    s = make_demo_services(workspace, runtime=runtime, literature=svc)
    s.direction.set_text("面向低资源语言的检索增强生成方法", expected_revision=0, actor=Actor.user())
    original = ExploreServices.make_call

    def make_call(self: Any, role: str, *args: Any, **kwargs: Any) -> Any:
        if role == "literature_scout":
            raise RoleUnset("no model for literature_scout")
        return original(self, role, *args, **kwargs)

    monkeypatch.setattr(ExploreServices, "make_call", make_call)
    job = s.jobs.create("scan", {}, actor=Actor.user())
    ctx = RecordingJobContext(s, job.id)
    result = await scan_pipeline(ctx, s, ScanParams(job_id=job.id))
    assert result.outcome == "done"  # the failed scout only skips the expansion
    assert "scan:literature" in ctx.steps
    sent = [q for source in svc.corpus_sources.values() for q in source.queries]
    assert sent  # fallback queries still search


ZH_CARD = {
    "title": "误差相关标签延迟下 e 值序贯检验的误报失效与有界缓冲修正",
    "problem": "标签延迟时，按到达顺序累积证据的检验是否仍能控制误报，目前没有系统的研究。",
    "hypothesis": "延迟与误差相关时 E[e | F_arrival] ≤ 1 不再成立，对到达 filtration 可测的缓冲修正可以恢复校准。",
    "method": "对到达 filtration 定义有界缓冲 B 的生成序 e 过程，用 B=∞ 的离线 oracle 度量额外的保守性。",
    "claimed_delta": "首次把延迟与误差的相关性和误报控制联系起来。",
    "queries": [
        "delayed labels concept drift detection false alarm rate",
        "sequential test delayed feedback calibration",
        "label delay selection bias drift detection",
    ],
}


@pytest.mark.parametrize("prefix", [[], ["标签延迟", "误报", "校准", "序贯检验", "漂移"]])
async def test_a_chinese_card_ranks_works_by_its_english_queries_not_by_stray_latin_words(
    prefix: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """First real run: "filtration" and "oracle" in a Chinese card put membranes and an operating-room trial
    called ORACLE before every paper on concept drift."""
    from orange_core.literature.model import Work, WorkIds
    from orange_core.literature.service import SearchResults

    def work(n: int, title: str, abstract: str) -> Work:
        return Work(ids=WorkIds(doi=f"10.1000/{n}"), title=title, abstract=abstract)

    works = [
        work(1, "Operating room air filtration: the ORACLE trial", "Air filtration and surgical infections. " * 6),
        work(2, "Filtration membranes for water separation", "Filtration of particles by a membrane. " * 6),
        work(3, "Concept drift detection with delayed labels", "Label delay in stream drift detection. " * 6),
    ]
    async def search(query: str, **kwargs: Any) -> SearchResults:
        # Keep all three candidates in the pool regardless of which queries found them.
        return SearchResults(query=query, outgoing_query=query, privacy_mode="keywords_only", works=works)

    svc = FakeLiteratureService()
    monkeypatch.setattr(svc, "search", search)
    card = {**ZH_CARD, "queries": [*prefix, *ZH_CARD["queries"]]}
    sent = pipelines.verify_queries(card, language="en")
    found = await pipelines.novelty_lookup(svc, pipelines._lookup_card(card), sent, limit=3)
    assert len(found.works) == 3 and found.works[0].key == works[2].key
    assert sent[:3] == ZH_CARD["queries"]
    assert not any("filtration" in q or "oracle" in q for q in sent), sent


async def test_full_semantic_search_uses_the_english_card() -> None:
    from orange_core.literature import LiteratureSettings

    svc = FakeLiteratureService(config=LiteratureSettings(external_search="full"))
    found = await pipelines.verify_literature(svc, ZH_CARD, language="en")
    assert found.semantic_query and not contains_cjk(found.semantic_query)
    assert ZH_CARD["queries"][0] in found.semantic_query
    assert ZH_CARD["queries"][1] in found.semantic_query


@pytest.mark.parametrize("card", [
    {"title": "Drift detection with delayed labels", "method": "An e-process.", "queries": ["concept drift"]},
    {"title": "标签延迟下的漂移检测", "method": "序贯检验", "queries": []},
    {"title": "标签延迟下的漂移检测", "method": "序贯检验", "queries": ["标签延迟 漂移"]},
])
def test_other_cards_are_searched_as_they_are(card: dict[str, Any]) -> None:
    assert pipelines._search_card(card) is card
