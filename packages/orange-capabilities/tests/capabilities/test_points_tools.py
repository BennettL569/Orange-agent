"""Research-point tools against real PointService / QuestionService on a temporary workspace."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from orange_capabilities import ReferenceNotVerified, ToolServices
from orange_capabilities.testing import assert_json_safe
from orange_capabilities.tools import points as tools
from orange_capabilities.tools.points import (
    ClosestWorkInput,
    Differences,
    PointPatch,
    ResourcesPatch,
    ValidationPatch,
)
from orange_core.clock import utcnow
from orange_core.errors import ConflictError, ValidationFailed
from orange_core.events import Actor
from orange_core.experiments import ExperimentService
from orange_core.literature import InvalidIdentifier
from orange_core.plans import PlanService
from orange_core.points import Action, InvalidTransition, PointNotFound, PointStatus, card_digest
from orange_core.points.experiment_evidence import EvidenceRequest
from orange_core.points.model import ValidationKind
from orange_core.runtime_api import ToolContext
from orange_core.workspace import Workspace
from pydantic import ValidationError

Scores = Callable[[float], dict[str, Any]]


def last_event(ws: Workspace, type_: str) -> Any:
    return [e for e in ws.events.iter_events(0) if e.type == type_][-1]


# --- reading -------------------------------------------------------------------------------------------


def test_list_points_ranks_filters_and_limits(
    ctx: ToolContext, services: ToolServices, scores: Scores, tmp_path: Path
) -> None:
    assert tools.list_points(ctx) == {"items": [], "total": 0, "truncated": False}
    weak = services.points.create_candidate(title="Weak idea", problem="p", hypothesis="h", scores=scores(2))
    strong = services.points.create_candidate(
        title="Strong idea", problem="p", hypothesis="h", scores=scores(4)
    )
    services.points.add_user_point("My own idea about meshes")

    out = tools.list_points(ctx)
    assert_json_safe(out, tmp_path)
    assert [row["id"] for row in out["items"]][:2] == [strong.id, weak.id]  # best composite first
    assert out["total"] == 3 and not out["truncated"]
    row = out["items"][0]
    assert row["status"] == "candidate" and row["origin"] == "agent" and row["passes_gates"] is True
    assert row["primary_target"] == "iclr" and isinstance(row["primary_score"], float)
    assert "needs_input" not in row  # false flags are left out

    assert [r["origin"] for r in tools.list_points(ctx, origin="user")["items"]] == ["user"]  # type: ignore[arg-type]
    assert tools.list_points(ctx, status=PointStatus.QUEUED)["total"] == 1  # verify_mode auto
    limited = tools.list_points(ctx, limit=1)
    assert len(limited["items"]) == 1 and limited["truncated"] and limited["total"] == 3
    assert len(tools.list_points(ctx, limit=10_000)["items"]) == 3  # clamped, not an error

    services.points.archive(weak.id, "not interesting")
    assert weak.id not in [r["id"] for r in tools.list_points(ctx)["items"]]
    assert [r["id"] for r in tools.list_points(ctx, status=PointStatus.ARCHIVED)["items"]] == [weak.id]


def test_experiment_evidence_is_read_only_for_the_agent(
    ctx: ToolContext, services: ToolServices, scores: Scores, ws: Workspace, tmp_path: Path
) -> None:
    point = services.points.create_candidate(title="Evidence", problem="p", hypothesis="h", scores=scores(4))
    src = tmp_path / "runs"
    ids: dict[str, list[str]] = {"method": [], "baseline": []}
    for arm, base in (("method", 0.9), ("baseline", 0.5)):
        for seed in (1, 2, 3):
            folder = src / f"{arm}{seed}"
            folder.mkdir(parents=True)
            (folder / "run.json").write_text('{"exit_code": 0}', encoding="utf-8")
            line = f'{{"name": "acc", "value": {base + seed / 100}, "seed": {seed}}}\n'
            (folder / "metrics.jsonl").write_text(line, encoding="utf-8")
            (folder / "stdout.log").write_text(f"{arm} {seed}\n", encoding="utf-8")
            ids[arm].append(ExperimentService(ws).import_run(folder, point_id=point.id).run.id)
    services.points.record_evidence(point.id, EvidenceRequest(metric="acc", better="higher", **ids))

    card = tools.get_point(ctx, point.id)
    assert_json_safe(card, tmp_path)
    evidence = card["experiment_evidence"]
    assert evidence["e_score"] == 3 and evidence["valid"] is True
    assert set(evidence["rigor_from"].values()) == {"user"} and len(evidence["rigor_from"]) == 5
    assert len(evidence["runs"]) == 6
    assert not [name for name in tools.__all__ if "evidence" in name]


def test_the_agent_is_told_what_the_experiment_plan_answers(
    ctx: ToolContext, services: ToolServices, scores: Scores, ws: Workspace, tmp_path: Path
) -> None:
    point = services.points.create_candidate(title="Evidence", problem="p", hypothesis="h", scores=scores(4))
    plan = {
        "hypothesis": "h", "metrics": [{"name": "acc", "better": "higher"}], "baselines": [{"name": "CNN"}],
        "datasets": [{"name": "D1"}], "seeds": 1, "success": "better", "stop": "a week",
    }  # fmt: skip
    PlanService(ws).lock(point.id, plan=plan, draft_seq=0, plan_seq=0)
    start = (utcnow() + timedelta(minutes=5)).isoformat()
    ids = []
    for label, value in (("method", 0.9), ("CNN", 0.8)):
        folder = tmp_path / label
        folder.mkdir()
        run = {"exit_code": 0, "seed": 1, "started_at": start, "labels": {"plan": label}}
        (folder / "run.json").write_text(json.dumps(run), encoding="utf-8")
        (folder / "metrics.json").write_text(json.dumps({"acc": value}), encoding="utf-8")
        ids.append(ExperimentService(ws).import_run(folder, point_id=point.id, title="t").run.id)
    swap = {"no_post_hoc_metric_swap": False}
    request = EvidenceRequest(metric="acc", better="higher", method=ids[:1], baseline=ids[1:], rigor=swap)
    services.points.record_evidence(point.id, request)
    evidence = tools.get_point(ctx, point.id)["experiment_evidence"]
    assert evidence["rigor"]["preregistered_metric"] is True
    assert evidence["rigor"]["no_post_hoc_metric_swap"] is False
    who = evidence["rigor_from"]
    assert who["preregistered_metric"] == "plan"
    assert {who[item] for item in who if item != "preregistered_metric"} == {"user"}


def test_get_point_is_compact_and_complete(
    ctx: ToolContext, services: ToolServices, scores: Scores, tmp_path: Path
) -> None:
    point = services.points.create_candidate(
        title="GNN surrogates for adaptive meshes",
        problem="Meshes are expensive. " * 200,
        hypothesis="A message-passing surrogate matches FEM within 5% error at 10x lower cost.",
        method="Train an MPNN on adaptive meshes.",
        risks=["data scarcity"] * 30,
        scores=scores(4),
    )
    question = services.questions.ask(
        "Which mesh dataset should we use?",
        "It changes the benchmark.",
        category="dataset",
        point_id=point.id,
        asked_by="verifier",
    )
    card = tools.get_point(ctx, f" {point.id} ")
    assert_json_safe(card, tmp_path)
    assert card["id"] == point.id and card["status"] == "candidate" and card["origin"] == "agent"
    assert len(card["problem"]) <= 1200 and card["problem"].endswith("…")
    assert len(card["risks"]) == 10
    assert card["scores"]["N"] == {"value": 4.0, "judges": 3, "evidence": ["doi:10.1/x"]}
    assert card["primary_target"] == "iclr" and isinstance(card["composite"], float)
    conclusion = card["conclusion"]
    assert conclusion["value"] in {"recommend", "doable_with_gaps", "not_recommended"}
    assert conclusion["reason"] and not conclusion["reason"].startswith("points.")  # rendered text
    assert card["open_questions"] == [{"id": question.id, "text": question.text, "blocking": True}]
    assert card["flags"] == {"needs_input": True}
    assert card["revision"] == services.points.get(point.id).revision
    assert card["recent_history"][0]["by"] == "agent:explorer"
    assert "provenance" not in card and "history" not in card
    with pytest.raises(PointNotFound):
        tools.get_point(ctx, "P9999")


def test_chat_sees_what_the_reasoning_check_covers(ctx: ToolContext, services: ToolServices, scores: Scores) -> None:
    points = services.points
    pid = points.create_candidate(title="Reasoned point", scores=scores(4)).id
    points.transition(pid, Action.ENQUEUE)
    points.transition(pid, Action.START_VERIFY)
    base = {"kind": "control", "severity": "fixable", "raised_by": ["a"], "state": "todo"}
    defects = [
        {**base, "id": "D1", "statement": "No control arm. " * 100, "repair": "Add one."},
        {**base, "id": "D2", "statement": "Seeds missing.", "done": True},
    ]
    points.finish_verification(
        pid, PointStatus.VERIFIED, evidence_type="reasoning", upgrade_experiment="Run it",
        reasoning_reviews=[{"model": f"{f}:1", "family": f, "passed": True} for f in "ab"],
        reasoning_check={
            "rule": "defects-1", "outcome": "passed", "defects": defects,
            "card_digest": card_digest(points.get(pid)),
        },
    )
    sentence = "No fatal flaw found by reasoning; still to fix: 1"
    [row] = tools.list_points(ctx)["items"]
    assert row["status_text"] == sentence and row["open_fixes"] == 1
    card = tools.get_point(ctx, pid)
    assert card["status_text"] == sentence
    check = card["reasoning_check"]
    assert check["outcome"] == "passed" and check["open_fixes"] == 1
    assert [(i["id"], i["state"], i.get("done")) for i in check["items"]] == [("D1", "todo", None), ("D2", "todo", True)]
    assert len(check["items"][0]["statement"]) <= 400 and check["items"][0]["repair"] == "Add one."

    points.update_fields(pid, {
        "hypothesis": "A revised claim", "revisions": [{"ts": "2026-12-30T00:00:00Z", "seq": 10**6}],
    })
    revised = "Card changed, not checked again yet"
    [row] = tools.list_points(ctx)["items"]
    assert row["status_text"] == revised and row["revision_pending"] is True
    card = tools.get_point(ctx, pid)
    assert card["status_text"] == revised and card["revision_pending"] is True


def test_what_the_chat_learns_of_the_users_judgement(ctx: ToolContext, services: ToolServices) -> None:
    """The archive reason, held back or not, and nothing of a rating: what PRIVACY.md and the guide (12.1) say."""
    points = services.points
    point = points.create_candidate(title="Idea", problem="p", hypothesis="h")
    points.rate(
        point.id, "not_worth", digest=card_digest(point), seen_before=True, reason="RATED so", known_work="NAMED work"
    )
    points.archive(point.id, "ARCHIVED for this")
    points.withhold_notes([point.id], True)
    told = str(tools.get_point(ctx, point.id))
    assert "ARCHIVED for this" in told
    assert not any(word in told for word in ("RATED", "NAMED", "not_worth"))


# --- adding --------------------------------------------------------------------------------------------


def test_add_point_on_behalf_of_the_user(
    ctx: ToolContext, ws: Workspace, configure: Callable[..., None], tmp_path: Path
) -> None:
    out = tools.add_point(
        ctx,
        "Use graph neural networks as surrogates for adaptive-mesh PDE solvers",
        hypothesis="GNN surrogates generalise across mesh resolutions.",
        dataset="AirfRANS",
        papers=[
            "10.1109/CVPR.2016.90",
            "  ",
            "/Volumes/private/drafts/my-unpublished.pdf",
            f"{ws.root}/references/pdf/lewis2020.pdf",
            "file:///Volumes/Secret%20Drive/clientX/paper.pdf",
            f"file://{ws.root}/references/pdf/he2016.pdf",
        ],
        venue="iclr",
    )
    dump = assert_json_safe(out, tmp_path)
    assert "/Volumes/private" not in dump  # absolute paths outside the workspace never leave
    assert "Secret" not in dump and "clientX" not in dump  # file: URLs neither
    card = out["point"]
    assert out["queued"] is True and card["status"] == "queued" and card["origin"] == "user"
    assert card["user_inputs"]["venue"] == "venue/iclr"  # bare slug resolved to the profile id
    assert card["user_inputs"]["papers"] == [
        "10.1109/CVPR.2016.90",
        "…/my-unpublished.pdf",
        "references/pdf/lewis2020.pdf",
        "…/paper.pdf",
        "references/pdf/he2016.pdf",
    ]
    assert tools.get_point(ctx, card["id"])["user_inputs"]["papers"] == card["user_inputs"]["papers"]
    assert card["resources"]["datasets"] == ["AirfRANS"]
    assert last_event(ws, "point.created").actor == Actor.agent("chat")  # the agent acted for the user

    configure(ws, {"points": {"verify_mode": "manual"}})
    manual = tools.add_point(ctx, "Another idea", title="Idea two", venue="some unknown venue")
    assert manual["queued"] is False and manual["point"]["status"] == "unverified"
    assert manual["point"]["title"] == "Idea two"
    assert manual["point"]["user_inputs"]["venue"] == "some unknown venue"  # kept as given
    with pytest.raises(ValidationFailed):
        tools.add_point(ctx, "   ")


# --- editing -------------------------------------------------------------------------------------------


async def test_update_point_merges_nested_fields_and_checks_revision(
    ctx: ToolContext, services: ToolServices, ws: Workspace, tmp_path: Path
) -> None:
    point = services.points.add_user_point("Idea", method="old method")
    services.points.edit(
        point.id,
        {
            "validation": {"kind": "experiment", "kill_criteria": "error > 20%"},
            "resources": {"compute": "1 GPU"},
        },
        expected_revision=point.revision,
    )
    current = services.points.get(point.id)
    patch = PointPatch(
        title="Sharper title",
        method="new method",
        validation=ValidationPatch(mve_plan="Train on 100 meshes"),
        resources=ResourcesPatch(datasets=["AirfRANS"]),
    )
    out = await tools.update_point(ctx, point.id, patch, expected_revision=current.revision)
    assert_json_safe(out, tmp_path)
    assert out["changed"] == ["method", "resources", "title", "validation"]
    after = services.points.get(point.id)
    assert after.title == "Sharper title" and after.method == "new method"
    assert after.validation.kind is ValidationKind.EXPERIMENT  # untouched nested fields are kept
    assert after.validation.kill_criteria == "error > 20%"
    assert after.validation.mve_plan == "Train on 100 meshes"
    assert after.resources.compute == "1 GPU" and after.resources.datasets == ["AirfRANS"]
    assert last_event(ws, "point.updated").actor == Actor.user("chat")  # approved by the user

    with pytest.raises(ConflictError):  # stale revision
        await tools.update_point(ctx, point.id, PointPatch(title="x"), expected_revision=current.revision)
    with pytest.raises(ValidationFailed):  # nothing to change
        await tools.update_point(ctx, point.id, PointPatch(), expected_revision=after.revision)
    with pytest.raises(ValidationError):  # fields outside the card text are not in the schema
        PointPatch.model_validate({"status": "verified"})
    same = await tools.update_point(
        ctx, point.id, PointPatch(title="Sharper title"), expected_revision=after.revision
    )
    assert same["changed"] == [] and services.points.get(point.id).revision == after.revision


@respx.mock
async def test_update_point_verifies_closest_work(
    ctx: ToolContext, services: ToolServices, cvpr_message: dict[str, Any]
) -> None:
    respx.get(url__regex=r"https://api\.openalex\.org/works/.+").mock(return_value=httpx.Response(404))
    respx.get(url__regex=r"https://api\.crossref\.org/works/10\.1109/cvpr\.2016\.90").mock(
        return_value=httpx.Response(200, json=cvpr_message)
    )
    respx.get(url__regex=r"https://api\.crossref\.org/works/.+").mock(
        return_value=httpx.Response(404, text="Resource not found.")
    )
    respx.get(url__regex=r"https://doi\.org/ra/.+").mock(  # registration agency of an unknown DOI
        return_value=httpx.Response(200, json=[{"DOI": "10.9999/made-up", "status": "DOI does not exist"}])
    )
    point = services.points.add_user_point("Residual idea")
    patch = PointPatch(
        closest_work=[
            ClosestWorkInput(key="doi:10.1109/CVPR.2016.90", differences=Differences(method="adds attention"))
        ]
    )
    out = await tools.update_point(ctx, point.id, patch, expected_revision=point.revision)
    assert out["changed"] == ["closest_work"]
    stored = services.points.get(point.id).closest_work
    assert [(w.key, w.verified, w.differences) for w in stored] == [
        ("doi:10.1109/cvpr.2016.90", True, {"method": "adds attention"})
    ]
    assert out["point"]["closest_work"][0]["title"].startswith("Deep Residual Learning")

    revision = services.points.get(point.id).revision
    hallucinated = PointPatch(closest_work=[ClosestWorkInput(key="doi:10.9999/made-up")])
    with pytest.raises(ReferenceNotVerified) as err:  # an invented DOI never reaches the card
        await tools.update_point(ctx, point.id, hallucinated, expected_revision=revision)
    assert err.value.details["issues"] == ["not_found"]
    with pytest.raises(InvalidIdentifier):
        await tools.update_point(
            ctx,
            point.id,
            PointPatch(closest_work=[ClosestWorkInput(key="isbn:123")]),
            expected_revision=revision,
        )
    assert services.points.get(point.id).revision == revision


@respx.mock
async def test_update_point_rejects_and_merges_repeated_closest_work(
    ctx: ToolContext, services: ToolServices, cvpr_message: dict[str, Any], load_fixture: Callable[[str], Any]
) -> None:
    """Regression: one work listed several times was looked up once per copy and stored repeatedly."""
    openalex = load_fixture("openalex.work.by_doi.json")
    openalex.update(
        id="https://openalex.org/W2194775991",
        doi="https://doi.org/10.1109/cvpr.2016.90",
        ids={"openalex": "https://openalex.org/W2194775991", "doi": "https://doi.org/10.1109/cvpr.2016.90"},
        title="Deep Residual Learning for Image Recognition",
        display_name="Deep Residual Learning for Image Recognition",
    )
    by_id = respx.get("https://api.openalex.org/works/W2194775991").mock(
        return_value=httpx.Response(200, json=openalex)
    )
    respx.get(url__regex=r"https://api\.openalex\.org/works/.+").mock(return_value=httpx.Response(404))
    crossref = respx.get(url__regex=r"https://api\.crossref\.org/works/10\.1109/cvpr\.2016\.90").mock(
        return_value=httpx.Response(200, json=cvpr_message)
    )
    point = services.points.add_user_point("Residual idea")

    for keys in (
        ["doi:10.1109/CVPR.2016.90"] * 3,
        ["doi:10.1109/CVPR.2016.90", "doi:10.1109/cvpr.2016.90"],  # same key, other spelling
    ):
        patch = PointPatch(closest_work=[{"key": k} for k in keys])  # type: ignore[misc]
        with pytest.raises(ValidationFailed) as err:
            await tools.update_point(ctx, point.id, patch, expected_revision=point.revision)
        assert err.value.details == {"keys": ["doi:10.1109/cvpr.2016.90"]}
    assert not respx.calls  # refused before any lookup
    assert services.points.get(point.id).revision == point.revision

    # two identifiers of one work: verified, stored once, notes merged (first wins), reported
    patch = PointPatch(
        closest_work=[
            ClosestWorkInput(
                key="doi:10.1109/CVPR.2016.90", differences=Differences(method="adds attention")
            ),
            ClosestWorkInput(
                key="openalex:W2194775991", differences=Differences(method="other", data="new dataset")
            ),
        ]
    )
    out = await tools.update_point(ctx, point.id, patch, expected_revision=point.revision)
    assert by_id.called and crossref.called
    assert out["merged_duplicates"] == ["openalex:W2194775991"]
    stored = services.points.get(point.id).closest_work
    assert [(w.key, w.verified, w.differences) for w in stored] == [
        ("doi:10.1109/cvpr.2016.90", True, {"method": "adds attention", "data": "new dataset"})
    ]


# --- verification queue ----------------------------------------------------------------------------------


def test_request_verification(
    ctx: ToolContext, services: ToolServices, ws: Workspace, scores: Scores
) -> None:
    candidate = services.points.create_candidate(title="Cand", problem="p", hypothesis="h", scores=scores(4))
    out = tools.request_verification(ctx, candidate.id)
    assert out == {
        "point_id": candidate.id,
        "previous_status": "candidate",
        "status": "queued",
        "queued": True,
        "changed": True,
        "revision": services.points.get(candidate.id).revision,
    }
    assert last_event(ws, "point.transitioned").actor == Actor.agent("chat")
    again = tools.request_verification(ctx, candidate.id)
    assert again["changed"] is False and again["status"] == "queued"

    other = services.points.create_candidate(title="Other", problem="p", hypothesis="h", scores=scores(4))
    services.points.transition(other.id, Action.ARCHIVE, reason="not now")
    with pytest.raises(InvalidTransition):
        tools.request_verification(ctx, other.id)



async def test_closest_work_by_pubmed_id_and_openreview_id(services: ToolServices, tmp_path: Path) -> None:
    """A PubMed id is verified through Europe PMC; an OpenReview id cannot be looked up anonymously."""
    from orange_capabilities.testing import tool_context
    from orange_core.config import LiteratureSection
    from orange_core.literature import LiteratureService
    from orange_core.literature.testing import make_test_http

    title = "A pneumonia outbreak associated with a new coronavirus of probable bat origin"
    doi = "10.1038/s41586-020-2012-7"
    literature = LiteratureService(
        make_test_http(tmp_path / "pubmed", max_retries=0), LiteratureSection(sources=["crossref", "europepmc"])
    )
    ctx = tool_context(ToolServices.wrap(services, literature=literature))
    article = {
        "hitCount": 1,
        "result": {
            "id": "32015507",
            "source": "MED",
            "pmid": "32015507",
            "doi": doi,
            "title": title + ".",
            "pubYear": "2020",
            "authorList": {"author": [{"lastName": "Zhou", "firstName": "Peng"}]},
            "pubTypeList": {"pubType": ["Journal Article"]},
        },
    }
    crossref = {
        "status": "ok",
        "message-type": "work",
        "message": {
            "DOI": doi,
            "title": [title],
            "author": [{"family": "Zhou", "given": "Peng"}],
            "issued": {"date-parts": [[2020]]},
            "type": "journal-article",
        },
    }
    point = services.points.add_user_point("Bat coronavirus idea")
    with respx.mock() as router:
        router.get("https://www.ebi.ac.uk/europepmc/webservices/rest/article/MED/32015507").mock(
            return_value=httpx.Response(200, json=article)
        )
        router.get(url__regex=r"https://api\.crossref\.org/works/.+").mock(
            return_value=httpx.Response(200, json=crossref)
        )
        out = await tools.update_point(
            ctx,
            point.id,
            PointPatch(closest_work=[ClosestWorkInput(key="pmid:32015507")]),
            expected_revision=point.revision,
        )
    assert out["changed"] == ["closest_work"]
    stored = services.points.get(point.id).closest_work
    assert [(w.key, w.verified) for w in stored] == [(f"doi:{doi}", True)]
    revision = services.points.get(point.id).revision
    with pytest.raises(ReferenceNotVerified) as err:
        await tools.update_point(
            ctx,
            point.id,
            PointPatch(closest_work=[ClosestWorkInput(key="openreview:gbxhesw4UH")]),
            expected_revision=revision,
        )
    assert err.value.details["issues"] == ["identifier_uncheckable"]
    assert services.points.get(point.id).revision == revision
    assert "title" in str(err.value)


async def test_closest_work_by_openreview_key_with_its_title(services: ToolServices, tmp_path: Path) -> None:
    """An OpenReview-only work (no DOI, no arXiv id) from search_literature can be recorded: its key is
    checked together with its title."""
    from orange_capabilities.testing import tool_context
    from orange_core.config import LiteratureSection
    from orange_core.literature import LiteratureService
    from orange_core.literature.sources.openreview import OPENREVIEW_API
    from orange_core.literature.testing import make_test_http

    title = "RESCUE: Retrieval Augmented Secure Code Generation"
    note = {
        "id": "gbxhesw4UH",
        "forum": "gbxhesw4UH",
        "cdate": 1758000000000,
        "mdate": 1758000000000,
        "pdate": 1758000000000,
        "invitations": ["ICLR.cc/2026/Conference/-/Submission"],
        "content": {
            "title": {"value": title},
            "authors": {"value": ["Weisong Shi"]},
            "venue": {"value": "ICLR 2026 Conference Submission"},
            "venueid": {"value": "ICLR.cc/2026/Conference/Submission"},
        },
    }  # handmade after the recorded /notes/search answer
    literature = LiteratureService(
        make_test_http(tmp_path / "openreview", max_retries=0), LiteratureSection(sources=["openreview"])
    )
    ctx = tool_context(ToolServices.wrap(services, literature=literature))
    point = services.points.add_user_point("Secure code generation idea")
    with respx.mock() as router:
        search = router.get(f"{OPENREVIEW_API}/notes/search").mock(
            return_value=httpx.Response(200, json={"count": 1, "notes": [note]})
        )
        with pytest.raises(ReferenceNotVerified) as err:  # without the title: nothing to check it by
            await tools.update_point(
                ctx,
                point.id,
                PointPatch(closest_work=[ClosestWorkInput(key="openreview:gbxhesw4UH")]),
                expected_revision=point.revision,
            )
        assert err.value.details["issues"] == ["identifier_uncheckable"] and "title" in str(err.value)
        assert search.call_count == 0
        out = await tools.update_point(
            ctx,
            point.id,
            PointPatch(closest_work=[ClosestWorkInput(key="openreview:gbxhesw4UH", title=title)]),
            expected_revision=point.revision,
        )
        # a title of another note: the id is not among the hits, so it is not verified
        with pytest.raises(ReferenceNotVerified):
            await tools.update_point(
                ctx,
                point.id,
                PointPatch(closest_work=[ClosestWorkInput(key="openreview:zzzzzzzzzz", title=title)]),
                expected_revision=services.points.get(point.id).revision,
            )
    assert out["changed"] == ["closest_work"]
    stored = services.points.get(point.id).closest_work
    assert [(w.key, w.verified, w.title) for w in stored] == [("openreview:gbxhesw4UH", True, title)]


async def test_closest_work_by_openalex_key_without_openalex(services: ToolServices, tmp_path: Path) -> None:
    from orange_capabilities.testing import tool_context
    from orange_core.config import LiteratureSection
    from orange_core.literature import LiteratureService
    from orange_core.literature.testing import make_test_http

    literature = LiteratureService(
        make_test_http(tmp_path / "no-openalex", max_retries=0), LiteratureSection(sources=["crossref"])
    )
    ctx = tool_context(ToolServices.wrap(services, literature=literature))
    point = services.points.add_user_point("Some idea")
    with pytest.raises(ReferenceNotVerified) as err:
        await tools.update_point(
            ctx,
            point.id,
            PointPatch(closest_work=[ClosestWorkInput(key="openalex:W2626778328")]),
            expected_revision=point.revision,
        )
    assert err.value.details["issues"] == ["identifier_uncheckable"]
