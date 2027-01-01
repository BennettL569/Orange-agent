"""Regression tests for review findings on the points area (one test or group per finding)."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from orange_core.config import patch_config
from orange_core.errors import OrangeError, ValidationFailed
from orange_core.events import Actor, NewEvent
from orange_core.i18n import t
from orange_core.points import (
    Action,
    FieldNotEditable,
    InvalidTransition,
    PointService,
    PointStatus,
    allowed_actions,
    next_status,
)
from orange_core.points.model import ResearchPoint
from orange_core.points.scoring import InvalidPanel, build_conclusion
from orange_core.points.service import InvalidScore, UnverifiedReference, UpgradeExperimentMissing
from orange_core.points.views import (
    has_unsynced_edits,
    parse_point_md,
    render_views,
    sync_from_markdown,
    views_dir,
    write_views,
)
from orange_core.resources import locales_root
from orange_core.shared_types import Conclusion, Dimension, RigorItem
from orange_core.workspace import Workspace

PANEL = (("openai:gpt-5", "openai"), ("anthropic:claude", "anthropic"), ("deepseek:v3", "deepseek"))
ALL_R = {item.value: True for item in RigorItem}
VERIFIED_REF = {"key": "doi:10.1/prior", "title": "Prior art", "verified": True}


def panel(value: float, evidence: str = "doi:10.1/x") -> dict[str, Any]:
    return {
        "value": value,
        "evidence": [evidence],
        "judges": [{"model": m, "family": f, "value": value} for m, f in PANEL],
    }


def scores(**values: float) -> dict[str, Any]:
    return {dim: panel(v) for dim, v in values.items()}


def measured(value: float) -> dict[str, Any]:
    return {"value": value, "evidence": ["run:mve-1"]}


GOOD = scores(N=4, S=4, F=4, V=4, C=4)


@pytest.fixture
def svc(workspace: Workspace) -> PointService:
    workspace.save_config(patch_config(workspace.config, {"points": {"verify_mode": "manual"}}))
    return PointService(workspace)


def to_verifying(svc: PointService, pid: str) -> None:
    svc.request_verification(pid)
    svc.transition(pid, Action.START_VERIFY)


def verified(svc: PointService, title: str = "Graph transfer") -> str:
    p = svc.create_candidate(title=title, problem="p", hypothesis="h", scores=GOOD)
    to_verifying(svc, p.id)
    svc.finish_verification(
        p.id, "verified", evidence_type="experiment", scores={"E": measured(4)}, rigor=ALL_R
    )
    return p.id


def emit(ws: Workspace, type_: str, subject: str | None, data: dict[str, Any]) -> None:
    ws.commit(NewEvent(type=type_, actor=Actor.system("test"), subject=subject, data=data))


def section_edit(path: Path, name: str, body: str) -> None:
    text = path.read_text(encoding="utf-8")
    begin, end = f"<!-- orange:begin {name} -->\n", f"\n<!-- orange:end {name} -->"
    start = text.index(begin) + len(begin)
    stop = text.rindex(end)
    path.write_text(text[:start] + body + text[stop:], encoding="utf-8")


# --- 1. hard gates rank before the composite (§5.3.1) ---------------------------------------


def test_hard_gates_rank_before_composite(svc: PointService) -> None:
    gated = svc.create_candidate(title="near duplicate", scores=scores(N=1, S=5, F=5, V=5, C=5))
    solid = svc.create_candidate(title="solid", scores=scores(N=3, S=3, F=3, V=3, C=3))
    rows = {r.id: r for r in svc.list()}
    assert rows[gated.id].primary_score == pytest.approx(65.1, abs=0.1)
    assert rows[solid.id].primary_score == pytest.approx(60.0)
    assert not rows[gated.id].passes_gates and rows[solid.id].passes_gates
    assert rows[gated.id].conclusion is Conclusion.NOT_RECOMMENDED
    assert [r.id for r in svc.list()] == [solid.id, gated.id]
    ordered = sorted([svc.get(gated.id), svc.get(solid.id)], key=svc.priority_key)
    assert [p.id for p in ordered] == [solid.id, gated.id]
    svc.request_verification(gated.id)
    svc.request_verification(solid.id)
    assert [p.id for p in svc.verification_queue()] == [solid.id, gated.id]
    # pinning still wins over the gates
    svc.pin(gated.id)
    assert [r.id for r in svc.list()] == [gated.id, solid.id]


def test_rejected_and_unscored_points_do_not_pass_gates(svc: PointService) -> None:
    unscored = svc.create_candidate(title="unscored")
    assert not svc.summary(svc.get(unscored.id)).passes_gates
    p = svc.create_candidate(title="r", scores=GOOD)
    to_verifying(svc, p.id)
    svc.finish_verification(p.id, "rejected", evidence_type="experiment", scores={"E": measured(0)})
    assert not svc.summary(svc.get(p.id)).passes_gates


# --- 2. only verified canonical works can be cited (§5.3, §5.7) ------------------------------


@pytest.mark.parametrize(
    "ref",
    [
        {"key": "made-up-ref", "title": "x", "verified": True},
        {"key": "doi:10.1/x", "title": "x", "verified": False},
        {"key": "nonsense", "title": "x", "verified": False},
        {"key": "doi:", "title": "x", "verified": True},
        {"key": "isbn:123", "title": "x", "verified": True},
    ],
)
def test_unverified_references_are_refused(svc: PointService, workspace: Workspace, ref: dict) -> None:
    seq = workspace.events.last_seq
    with pytest.raises(UnverifiedReference) as info:
        svc.create_candidate(title="t", closest_work=[ref])
    assert info.value.code == "point.unverified_reference" and info.value.details["keys"] == [ref["key"]]
    with pytest.raises(UnverifiedReference):
        svc.create_candidate(title="t", refuted_by=ref)
    assert workspace.events.last_seq == seq
    p = svc.create_candidate(title="ok", closest_work=[VERIFIED_REF], scores=GOOD)
    with pytest.raises(UnverifiedReference):
        svc.edit(p.id, {"closest_work": [VERIFIED_REF, ref]}, expected_revision=p.revision)
    with pytest.raises(UnverifiedReference):
        svc.update_fields(p.id, {"refuted_by": ref})
    to_verifying(svc, p.id)
    seq = workspace.events.last_seq
    with pytest.raises(UnverifiedReference):
        svc.finish_verification(p.id, "rejected", evidence_type="experiment", refuted_by=ref)
    assert workspace.events.last_seq == seq
    point = svc.get(p.id)
    assert point.refuted_by is None and [w.key for w in point.closest_work] == ["doi:10.1/prior"]


def test_verified_references_are_accepted(svc: PointService) -> None:
    keys = ["doi:10.1145/1", "arxiv:2401.00001", "openalex:W123", "dblp:conf/x/Y24"]
    p = svc.create_candidate(title="t", closest_work=[{"key": k, "title": k, "verified": True} for k in keys])
    assert [w.key for w in p.closest_work] == keys
    p = svc.update_fields(p.id, {"refuted_by": VERIFIED_REF})
    assert p.conclusion is not None and p.conclusion.reason_key == "points.reason.novelty_refuted_by"


# --- 3. score rules are enforced at write time (§5.3) -----------------------------------------


def test_scores_are_reaggregated_from_the_panel(svc: PointService) -> None:
    claimed = {
        "value": 5,
        "disagreement": 0,
        "needs_human_review": False,
        "evidence": ["doi:10.1/x"],
        "judges": [
            {"model": "openai:a", "family": "openai", "value": 0},
            {"model": "anthropic:b", "family": "anthropic", "value": 5},
            {"model": "openai:c", "family": "openai", "value": 3},
        ],
    }
    p = svc.create_candidate(title="t", scores={**GOOD, "N": claimed})
    n = p.scores[Dimension.N]
    assert n.value == pytest.approx(8 / 3) and n.disagreement == 5 and n.needs_human_review
    # a disagreeing panel never yields "recommend"
    assert p.conclusion is not None and p.conclusion.value is not Conclusion.RECOMMEND
    assert p.conclusion.reason_key == "points.reason.judges_disagree"


@pytest.mark.parametrize(
    ("score", "error", "problem"),
    [
        ({**panel(4), "evidence": []}, InvalidScore, "missing_evidence"),
        ({**panel(4), "evidence": ["  "]}, InvalidScore, "missing_evidence"),
        ({"value": 4, "evidence": ["doi:10.1/x"]}, InvalidScore, "missing_panel"),
        ({**panel(4), "judges": panel(4)["judges"][:2]}, InvalidPanel, None),
        (
            {
                **panel(4),
                "judges": [{"model": f"openai:{i}", "family": "openai", "value": 4} for i in range(3)],
            },
            InvalidPanel,
            None,
        ),
        (
            {
                **panel(4),
                "judges": [{**j, "prompt_ref": "judge@1#aaa"} for j in panel(4)["judges"]],
            },
            InvalidPanel,
            None,
        ),
    ],
)
def test_invalid_scores_are_refused(
    svc: PointService, workspace: Workspace, score: dict, error: type, problem: str | None
) -> None:
    p = svc.create_candidate(title="t", scores=GOOD)
    seq = workspace.events.last_seq
    with pytest.raises(error) as info:
        svc.record_scores(p.id, {"F": score})
    if problem:
        assert info.value.details["problem"] == problem and info.value.details["dimension"] == "F"
    with pytest.raises(error):
        svc.create_candidate(title="t2", scores={"F": score})
    assert workspace.events.last_seq == seq


def test_paraphrased_prompts_and_measured_evidence(svc: PointService) -> None:
    judges = [{**j, "prompt_ref": f"judge@1#{h}"} for j, h in zip(panel(4)["judges"], "abc", strict=True)]
    p = svc.create_candidate(title="t", scores={"N": {**panel(4), "judges": judges}})
    assert p.scores[Dimension.N].value == 4
    to_verifying(svc, p.id)
    with pytest.raises(InvalidScore):  # E needs evidence too
        svc.finish_verification(p.id, "verified", evidence_type="experiment", scores={"E": {"value": 4}})
    p = svc.finish_verification(p.id, "inconclusive", evidence_type="experiment", scores={"E": measured(2)})
    assert p.scores[Dimension.E].evidence == ["run:mve-1"]


# --- 4. failed points stay in negative memory once archived (§5.5) ------------------------------


def test_archived_rejected_point_stays_in_negative_memory(svc: PointService, workspace: Workspace) -> None:
    p = svc.create_candidate(title="dead end", problem="p", hypothesis="h", scores=GOOD)
    to_verifying(svc, p.id)
    p = svc.finish_verification(p.id, "rejected", evidence_type="experiment", scores={"E": measured(0)})
    assert p.conclusion is not None and p.conclusion.next_step_key == "points.next_step.archive"
    assert [i.id for i in svc.negative_memory(include_rejected=True)] == [p.id]
    archived = svc.archive(p.id, "as suggested")
    assert archived.negative_memory and archived.archived_from is PointStatus.REJECTED
    items = svc.negative_memory()
    assert [(i.id, i.reason, i.status) for i in items] == [(p.id, "evidence_refuted", PointStatus.ARCHIVED)]
    assert [i.id for i in svc.negative_memory(include_rejected=True)] == [p.id]


def test_negative_memory_includes_failures_archived_without_the_flag(
    svc: PointService, workspace: Workspace
) -> None:
    user = svc.add_user_point("my idea", hypothesis="mine")
    to_verifying(svc, user.id)
    svc.finish_verification(user.id, "below_bar", evidence_type="experiment", scores={"E": measured(3)})
    # an older log: archived from below_bar without the negative-memory flag
    emit(workspace, "point.archived", user.id, {"action": "archive", "from": "below_bar"})
    assert not svc.get(user.id).negative_memory
    assert [i.id for i in svc.negative_memory()] == [user.id]
    other = svc.create_candidate(title="plain")
    svc.archive(other.id, "not now")
    assert other.id not in [i.id for i in svc.negative_memory()]


# --- 5. "3 rounds in a row" (§5.2) ----------------------------------------------------------


def test_age_candidates_counts_consecutive_rounds(svc: PointService, workspace: Workspace) -> None:
    assert workspace.config.explore.candidate_max_unselected_rounds == 3
    p = svc.create_candidate(title="c")
    assert svc.age_candidates([]) == []
    assert svc.get(p.id).rounds_unselected == 1
    assert svc.age_candidates([p.id], idem="r2") == []  # selected: the streak restarts
    assert svc.get(p.id).rounds_unselected == 0
    assert svc.age_candidates([p.id], idem="r2") == []  # replay
    rev = svc.get(p.id).revision
    assert svc.age_candidates([p.id]) == [] and svc.get(p.id).revision == rev  # already 0: no event
    assert svc.age_candidates([]) == [] and svc.age_candidates([]) == []
    point = svc.get(p.id)
    assert point.status is PointStatus.CANDIDATE and point.rounds_unselected == 2
    assert svc.age_candidates([]) == [p.id]
    assert svc.get(p.id).rounds_unselected == 3


# --- 6./7./9. localized view text --------------------------------------------------------------


def _critique(svc: PointService, pid: str, locale: str) -> str:
    return render_views(svc.get(pid), locale)["critique.md"]


def test_history_reasons_are_localized(workspace: Workspace) -> None:
    auto = PointService(workspace)
    assert workspace.config.points.verify_mode == "auto"
    user = auto.add_user_point("idea")
    assert user.history[-1].reason == "verify_mode_auto"
    agent = auto.create_candidate(title="a", scores=GOOD)
    to_verifying(auto, agent.id)
    auto.finish_verification(agent.id, "below_bar", evidence_type="experiment", scores={"E": measured(3)})
    aged = auto.create_candidate(title="old")
    auto.transition(aged.id, Action.AGE_OUT)
    free = auto.create_candidate(title="free")
    auto.archive(free.id, "duplicate of P0001")

    en = _critique(auto, user.id, "en")
    assert "| Queued automatically (verify_mode = auto) |" in en and "verify_mode_auto" not in en
    zh = _critique(auto, user.id, "zh-CN")
    assert "| 按自动验证设置加入验证队列 |" in zh
    for locale in ("en", "zh-CN"):
        below = _critique(auto, agent.id, locale)
        assert f"| {t('points.archive_reason.below_bar', locale)} |" in below
        assert "| below_bar |" not in below
        old = _critique(auto, aged.id, locale)
        assert f"| {t('points.archive_reason.aged_out', locale)} |" in old and "| aged_out |" not in old
        assert not any(term in below + old for term in ("negative memory", "负面记忆"))  # an internal name
    assert "| duplicate of P0001 |" in _critique(auto, free.id, "zh-CN")


def test_zh_views_use_chinese_punctuation(svc: PointService) -> None:
    p = svc.create_candidate(
        title="t",
        scores=GOOD,
        resources={"datasets": ["QM9", "ZINC"], "compute": "1 GPU-hour"},
        provenance={"models": ["a:1", "b:2"]},
    )
    to_verifying(svc, p.id)
    svc.finish_verification(p.id, "rejected", evidence_type="experiment", scores={"E": measured(0)})
    svc.record_venue_verdicts(
        p.id,
        [{"target_id": "ccf-b", "level": "below", "gaps": ["g"], "rationale": "r", "profile_version": "v1"}],
    )
    zh = render_views(svc.get(p.id), "zh-CN")
    text = "\n".join(zh.values())
    assert "- **状态：**已否决" in zh["point.md"]
    assert "**结论：**不建议做——实验否定了假设。建议归档。" in zh["point.md"]
    assert "。 " not in zh["point.md"] and " — 实验" not in text
    assert re.search(r"\*\*[^*\n]+:\*\*", text) is None  # no ASCII colon after a label
    assert "QM9、ZINC" in zh["point.md"] and "`a:1`、`b:2`" in zh["evidence.md"]
    assert "**还缺什么：**" in zh["venue-fit.md"] and "**判断理由：**r" in zh["venue-fit.md"]
    assert "_画像版本：v1_" in zh["venue-fit.md"]
    en = render_views(svc.get(p.id), "en")
    assert "- **Status:** Rejected" in en["point.md"]
    assert (
        "**Conclusion:** Not recommended — The experiment refuted the hypothesis. Archive it."
        in en["point.md"]
    )
    assert "QM9, ZINC" in en["point.md"] and "_Profile version: v1_" in en["venue-fit.md"]


def test_below_bar_status_label_is_distinct_in_zh() -> None:
    assert t("points.status.below_bar", "zh-CN") != t("points.verdict.below", "zh-CN")
    assert t("points.status.below_bar", "en") != t("points.verdict.below", "en")


@pytest.mark.parametrize("locale", ["en", "zh-CN"])
def test_readonly_notice_names_real_commands(svc: PointService, locale: str) -> None:
    p = svc.add_user_point("idea")
    files = render_views(svc.get(p.id), locale)
    for name in ("evidence.md", "critique.md", "venue-fit.md"):
        notice = files[name].splitlines()[1]
        assert f"orange point sync {p.id}" in notice and "point.md" in notice
        assert f"orange point {p.id}" not in notice
    catalog = json.loads((Path(locales_root()) / locale / "points.json").read_text(encoding="utf-8"))
    commands = re.findall(r"orange point (\w+)", " ".join(catalog.values()))
    assert set(commands) <= {
        "add",
        "list",
        "show",
        "verify",
        "select",
        "archive",
        "restore",
        "sync",
        "confirm",
        "assess",
    }


# --- 10. reasoning verification needs its upgrade experiment (§1.2, §5.3) ------------------------


def test_reasoning_verified_requires_upgrade_experiment(svc: PointService, workspace: Workspace) -> None:
    p = svc.create_candidate(title="t", scores=GOOD)
    to_verifying(svc, p.id)
    seq = workspace.events.last_seq
    with pytest.raises(UpgradeExperimentMissing) as info:
        svc.finish_verification(p.id, "verified", evidence_type="reasoning", upgrade_experiment="  ")
    assert info.value.code == "point.upgrade_experiment_missing"
    assert workspace.events.last_seq == seq and svc.get(p.id).status is PointStatus.VERIFYING
    done = svc.finish_verification(
        p.id, "verified", evidence_type="reasoning", upgrade_experiment="3-seed run on a QM9 subset"
    )
    assert done.status is PointStatus.VERIFIED
    assert done.validation.upgrade_experiment == "3-seed run on a QM9 subset"
    assert "3-seed run on a QM9 subset" in render_views(done, "zh-CN")["evidence.md"]


def test_upgrade_experiment_from_plan_or_point_evidence_type(svc: PointService) -> None:
    planned = svc.create_candidate(
        title="planned", validation={"kind": "reasoning", "upgrade_experiment": "small ablation"}
    )
    to_verifying(svc, planned.id)
    assert svc.finish_verification(planned.id, "verified", evidence_type="reasoning").status is (
        PointStatus.VERIFIED
    )
    # evidence type recorded on the point earlier also counts
    q = svc.create_candidate(title="q")
    to_verifying(svc, q.id)
    svc.update_fields(q.id, {"evidence_type": "reasoning"})
    with pytest.raises(UpgradeExperimentMissing):
        svc.finish_verification(q.id, "verified")
    # other outcomes / experiment verification do not need it
    assert svc.finish_verification(q.id, "inconclusive").status is PointStatus.INCONCLUSIVE
    r = svc.create_candidate(title="r", scores=GOOD)
    to_verifying(svc, r.id)
    svc.finish_verification(
        r.id, "verified", evidence_type="experiment", scores={"E": measured(4)}, rigor=ALL_R
    )


# --- 11. the slug can never leave the workspace -----------------------------------------------


def test_slug_is_not_patchable_and_is_validated(svc: PointService, workspace: Workspace) -> None:
    p = svc.create_candidate(title="Graph")
    with pytest.raises(FieldNotEditable):
        svc.update_fields(p.id, {"slug": "../../../../outside-ws"})
    with pytest.raises(ValueError):
        ResearchPoint(id="P1", origin="agent", title="t", status="candidate", slug="../x")
    with pytest.raises(ValueError):
        ResearchPoint(id="P1", origin="agent", title="t", status="candidate", slug="a" * 41)
    assert svc.get(p.id).slug == "graph"


def test_created_event_with_traversal_slug(workspace: Workspace) -> None:
    emit(
        workspace,
        "point.created",
        "P0001",
        {
            "display_id": "P0001",
            "point": {"origin": "agent", "status": "candidate", "title": "x", "slug": "../../../outside-ws"},
        },
    )
    point = workspace.state.points.get("P0001")
    assert point is not None and point.slug == ""
    written = write_views(workspace, "P0001")
    assert written.directory == workspace.paths.points / "P0001"
    assert not (workspace.root.parent / "outside-ws").exists()


def test_views_dir_never_escapes(workspace: Workspace) -> None:
    sneaky = ResearchPoint(id="P0001", origin="agent", title="t", status="candidate")
    sneaky.slug = "../../outside"  # plain assignment is not validated
    assert views_dir(workspace, sneaky) == workspace.paths.points / "P0001"
    sneaky.id = "../P0001"
    with pytest.raises(ValidationFailed):
        views_dir(workspace, sneaky)


# --- 12. edits that invalidate a verification mark the point stale ---------------------------


def test_edit_while_verifying_marks_stale(svc: PointService) -> None:
    p = svc.create_candidate(title="G", problem="p", hypothesis="h", scores=GOOD)
    to_verifying(svc, p.id)
    svc.edit(p.id, {"hypothesis": "different"}, expected_revision=svc.get(p.id).revision)
    r = svc.finish_verification(
        p.id, "verified", evidence_type="experiment", scores={"E": measured(4)}, rigor=ALL_R
    )
    assert r.status is PointStatus.VERIFIED
    assert r.flags.stale and r.flags.stale_reasons == ["edited_after_verification"]


def test_edit_while_archived_after_verification_then_restore(svc: PointService) -> None:
    pid = verified(svc)
    svc.archive(pid, "later")
    svc.edit(pid, {"hypothesis": "completely different"}, expected_revision=svc.get(pid).revision)
    r = svc.restore(pid)
    assert r.status is PointStatus.VERIFIED and r.flags.stale


@pytest.mark.parametrize("before_archive", ["candidate", "queued", "verifying"])
def test_edit_without_verification_at_stake_is_not_stale(svc: PointService, before_archive: str) -> None:
    p = svc.create_candidate(title="G", problem="p", hypothesis="h", scores=GOOD)
    if before_archive != "candidate":
        svc.request_verification(p.id)
    if before_archive == "verifying":
        svc.transition(p.id, Action.START_VERIFY)
    svc.archive(p.id)
    svc.edit(p.id, {"hypothesis": "new"}, expected_revision=svc.get(p.id).revision)
    restored = svc.restore(p.id)
    assert not restored.flags.stale


# --- 13. point.md round trip: one-line titles, marker lines in bodies -------------------------


def test_titles_are_single_line_everywhere(svc: PointService) -> None:
    a = svc.add_user_point("idea", title="Sparse attention\nfor retrieval")
    assert a.title == "Sparse attention for retrieval"
    b = svc.create_candidate(title="  Multi\n\tline   title ")
    assert b.title == "Multi line title"
    a = svc.edit(a.id, {"title": "New\r\ntitle"}, expected_revision=a.revision)
    assert a.title == "New title"
    with pytest.raises(ValidationFailed):
        svc.create_candidate(title="\n \n")


def test_multiline_title_from_the_log_round_trips(workspace: Workspace, svc: PointService) -> None:
    emit(
        workspace,
        "point.created",
        "P0001",
        {"display_id": "P0001", "point": {"origin": "user", "status": "unverified", "title": "Two\nlines"}},
    )
    path = write_views(workspace, "P0001").directory / "point.md"
    assert "# Two lines\n" in path.read_text(encoding="utf-8")
    assert not has_unsynced_edits(path) and sync_from_markdown(workspace, "P0001").patch == {}
    svc.pin("P0001")
    written = write_views(workspace, "P0001")
    assert not written.kept_point_md and path in written.files


def test_marker_lines_in_editable_text_round_trip(svc: PointService, workspace: Workspace) -> None:
    problem = "intro\n<!-- orange:end problem -->\n  <!-- orange:begin title -->\n\\<!-- orange:x -->\ntail"
    p = svc.create_candidate(
        title="#hashtag study",
        problem=problem,
        hypothesis="h",
        claimed_delta="<!-- orange:begin hypothesis -->\nfake\n<!-- orange:end hypothesis -->",
    )
    stored = svc.get(p.id)
    path = write_views(workspace, p.id).directory / "point.md"
    text = path.read_text(encoding="utf-8")
    _, fields = parse_point_md(text)
    assert fields["problem"] == stored.problem and fields["title"] == "#hashtag study"
    assert fields["hypothesis"] == "h"
    assert not has_unsynced_edits(path) and sync_from_markdown(workspace, p.id).patch == {}
    # a user-written marker-like line is imported literally
    section_edit(path, "method", "step 1\n\\<!-- orange:end method -->\nstep 2")
    result = sync_from_markdown(workspace, p.id)
    assert result.patch == {"method": "step 1\n<!-- orange:end method -->\nstep 2"}
    svc.sync_view(p.id)
    assert svc.get(p.id).method == "step 1\n<!-- orange:end method -->\nstep 2"
    assert not has_unsynced_edits(path) and sync_from_markdown(workspace, p.id).patch == {}


# --- 14. one verdict per target ----------------------------------------------------------------


def test_duplicate_venue_targets(svc: PointService, workspace: Workspace) -> None:
    p = svc.create_candidate(title="G", scores=GOOD)
    with pytest.raises(ValidationFailed) as info:
        svc.record_venue_verdicts(
            p.id, [{"target_id": "a", "level": "below"}, {"target_id": "a", "level": "meets"}]
        )
    assert info.value.details["duplicate_targets"] == ["a"]
    # a log written by someone else may still contain duplicates: the last one wins
    emit(
        workspace,
        "point.venue_assessed",
        p.id,
        {
            "verdicts": [
                {"target_id": "a", "level": "below"},
                {"target_id": "b", "level": "borderline"},
                {"target_id": "a", "level": "meets"},
            ]
        },
    )
    assert [(v.target_id, v.level.value) for v in svc.get(p.id).venue_fit] == [
        ("a", "meets"),
        ("b", "borderline"),
    ]
    svc.record_venue_verdicts(p.id, [{"target_id": "a", "level": "out_of_scope"}])
    point = svc.get(p.id)
    assert [(v.target_id, v.level.value) for v in point.venue_fit] == [
        ("a", "out_of_scope"),
        ("b", "borderline"),
    ]
    summary = svc.summary(point)
    assert (summary.best_target, summary.best_level.value if summary.best_level else None) == (
        "b",
        "borderline",
    )


# --- 15. bad input is an OrangeError (409 / 422), never a bare ValueError ---------------------


@pytest.mark.parametrize(
    ("status", "action", "ctx", "reason"),
    [
        ("selected", "start_work", {"stage": "bogus"}, "invalid_stage"),
        ("in_progress", "advance_stage", {"stage": "bogus"}, "invalid_stage"),
        ("in_progress", "advance_stage", {"stage": "writing", "current_stage": "bogus"}, "invalid_stage"),
        ("queued", "dequeue", {"origin": "bogus"}, "invalid_origin"),
        ("archived", "restore", {"origin": "bogus"}, "invalid_origin"),
    ],
)
def test_bad_context_raises_invalid_transition(status: str, action: str, ctx: dict, reason: str) -> None:
    with pytest.raises(InvalidTransition) as info:
        next_status(status, action, **ctx)
    assert info.value.reason == reason and info.value.http_status == 409
    for locale in ("en", "zh-CN"):
        assert t(f"points.transition_error.{reason}", locale) != f"points.transition_error.{reason}"


def test_service_bad_input_raises_orange_errors(svc: PointService) -> None:
    pid = verified(svc)
    svc.transition(pid, Action.SELECT, direction_confirmed=True, primary_venue="ccf-b")
    with pytest.raises(InvalidTransition) as info:
        svc.transition(pid, Action.START_WORK, stage="bogus")
    assert info.value.reason == "invalid_stage"
    q = svc.create_candidate(title="q")
    to_verifying(svc, q.id)
    for call in (
        lambda: svc.finish_verification(q.id, "verified", evidence_type="bogus"),
        lambda: svc.list(status="bogus"),
        lambda: svc.list(status=["queued", "bogus"]),
        lambda: svc.list(origin="bogus"),
    ):
        with pytest.raises(ValidationFailed) as err:
            call()
        assert isinstance(err.value, OrangeError) and err.value.http_status == 422


# --- 16. booleans are strict ---------------------------------------------------------------


@pytest.mark.parametrize("value", ["false", "true", 0, 1, "no"])
def test_non_boolean_rigor_and_flags_are_refused(svc: PointService, workspace: Workspace, value: Any) -> None:
    p = svc.create_candidate(title="t", scores=GOOD)
    seq = workspace.events.last_seq
    with pytest.raises(ValidationFailed):
        svc.record_scores(p.id, {"E": measured(4)}, rigor={**ALL_R, "fair_baseline": value})
    with pytest.raises(ValidationFailed):
        svc.set_flag(p.id, "paused", value)
    assert workspace.events.last_seq == seq


def test_reducers_skip_non_boolean_values(
    svc: PointService, workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The point of this test is non-boolean rigor / flag values the reducers must skip, so opt out of
    # strict payload validation (which would reject them at append).
    monkeypatch.delenv("ORANGE_STRICT_EVENT_PAYLOADS", raising=False)
    p = svc.create_candidate(title="t", scores=GOOD)
    emit(
        workspace,
        "point.scored",
        p.id,
        {"scores": {}, "rigor": {"fair_baseline": "false", "no_leakage": True}},
    )
    point = svc.get(p.id)
    assert RigorItem.FAIR_BASELINE not in point.rigor and point.rigor[RigorItem.NO_LEAKAGE] is True
    emit(workspace, "point.flagged", p.id, {"flag": "paused", "value": "false"})
    assert not svc.get(p.id).flags.paused


# --- 17. archived points: the next step is restore (or nothing) ------------------------------


def test_archived_point_next_step(svc: PointService) -> None:
    pid = verified(svc)
    live = svc.get(pid)
    assert live.conclusion is not None and live.conclusion.value is Conclusion.RECOMMEND
    archived = svc.archive(pid, "later")
    assert allowed_actions(archived) == [Action.RESTORE, Action.PURGE]
    assert archived.conclusion is not None
    assert archived.conclusion.value is Conclusion.RECOMMEND
    assert archived.conclusion.next_step_key == "points.next_step.restore"
    restored = svc.restore(pid)
    assert (
        restored.conclusion is not None
        and restored.conclusion.next_step_key == "points.next_step.assess_venues"
    )
    negative = svc.archive(pid, "dup", negative_memory=True)
    assert negative.conclusion is not None and negative.conclusion.next_step_key == "points.next_step.none"
    pure = build_conclusion(negative.model_copy(update={"negative_memory": False}), 80.0, primary_target="x")
    assert pure.next_step_key == "points.next_step.restore"
