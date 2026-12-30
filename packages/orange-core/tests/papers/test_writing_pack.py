"""Writing package export (plan M1a node 2): contents, determinism, exclusion rules, destinations, i18n."""

from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from orange_core.config import VenueTarget, patch_config
from orange_core.errors import ReadOnlyWorkspace
from orange_core.events import Actor
from orange_core.experiments import ExperimentService
from orange_core.i18n import t
from orange_core.literature import Library, Work, WorkIds
from orange_core.literature.model import Author
from orange_core.literature.service import (
    IssueCode,
    VerificationIssue,
    VerificationMethod,
    VerificationRecord,
)
from orange_core.papers import (
    PACK_FORMAT,
    PACK_VERSION,
    PackDestinationExists,
    PackDestinationInvalid,
    PackManifest,
    PackNoPoints,
    PackNotFound,
    PackTooManyPoints,
    build_writing_pack,
    export_writing_pack,
    find_pack,
    packs_dir,
    resolve_destination,
)
from orange_core.papers.model import PaperToml
from orange_core.papers.service import PaperService
from orange_core.points import PointNotFound, PointService, PointStatus, card_digest
from orange_core.points.states import Action
from orange_core.questions import QuestionService
from orange_core.shared_types import EvidenceType
from orange_core.venues.errors import VenueNotFound
from orange_core.workspace import Workspace

T0 = datetime(2026, 11, 28, 12, 0, 0, tzinfo=UTC)
T1 = datetime(2026, 11, 29, 8, 30, 0, tzinfo=UTC)
PANEL = (("openai:gpt-5", "openai"), ("anthropic:claude", "anthropic"), ("deepseek:v3", "deepseek"))
VENUE = "tier/ccf-b-ai-ml-conf"


def panel(value: float, rationale: str = "solid") -> dict[str, Any]:
    return {
        "value": value,
        "evidence": ["doi:10.1000/close"],
        "judges": [{"model": m, "family": f, "value": value, "rationale": f"{rationale} ({f})"} for m, f in PANEL],
    }


GOOD = {d: panel(4) for d in ("N", "S", "F", "V", "C")}

RUN_JSON = {
    "seed": 3,
    "commit": "0123456789abcdef0123456789abcdef01234567",
    "started_at": "2026-11-27T10:00:00Z",
    "ended_at": "2026-11-27T11:00:00Z",
    "exit_code": 0,
}


def _record(key: str, *, verified: bool = True, issues: tuple[VerificationIssue, ...] = ()) -> VerificationRecord:
    return VerificationRecord(
        verified=verified,
        exists=True,
        method=VerificationMethod.ARXIV if key.startswith("arxiv:") else VerificationMethod.DOI,
        work_key=key,
        issues=list(issues),
        checked_at=datetime(2026, 11, 20, tzinfo=UTC),
    )


def _work(doi: str | None, title: str, *, retracted: bool | None = None, arxiv: str | None = None) -> Work:
    return Work(
        ids=WorkIds(doi=doi, arxiv=arxiv),
        title=title,
        authors=[Author(family="Lovelace", given="Ada")],
        year=2024,
        venue="Journal of Tests",
        retracted=retracted,
    )


def _run_folder(root: Path, name: str) -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "run.json").write_text(json.dumps(RUN_JSON), encoding="utf-8")
    (folder / "metrics.json").write_text(json.dumps({"acc": 0.81, "loss": 0.2}), encoding="utf-8")
    (folder / f"{name}.txt").write_text(name, encoding="utf-8")
    return folder


@pytest.fixture
def project(workspace: Workspace, tmp_path: Path) -> dict[str, Any]:
    """Two points (one verified with reasoning, one only queued), a library with a verified, a
    retracted and an unverified entry, two runs (one void), an open question and a target."""
    cfg = patch_config(workspace.config, {"points": {"verify_mode": "manual"}})
    cfg.venues.targets = [VenueTarget(id=VENUE)]
    workspace.save_config(cfg)
    svc = PointService(workspace)
    p = svc.create_candidate(
        title="Graph transfer for molecules",
        problem="Molecule property prediction lacks labels.",
        hypothesis="Pretraining on citation graphs transfers to molecules.",
        motivation="Cheap labels.",
        method="GIN with contrastive pretraining",
        claimed_delta="First transfer from citation graphs to molecules.",
        validation={"kind": "reasoning", "upgrade_experiment": "3-seed run on a QM9 subset"},
        resources={"datasets": ["QM9"], "compute": "1 GPU-hour"},
        risks=["negative transfer"],
        closest_work=[
            {"key": "doi:10.1000/close", "title": "Close work", "year": 2024, "verified": True},
            {"key": "doi:10.1000/missing", "title": "Not in the library", "year": 2023, "verified": True},
        ],
        scores=GOOD,
        provenance={"models": ["deepseek:deepseek-v3.2"], "prompts": ["judge.score_v1@1#abc"]},
    )
    svc.transition(p.id, Action.ENQUEUE)
    svc.transition(p.id, Action.START_VERIFY)
    svc.finish_verification(
        p.id,
        PointStatus.VERIFIED,
        evidence_type=EvidenceType.REASONING,
        reasoning_reviews=[
            {"model": "openai:gpt-5", "family": "openai", "passed": True, "rationale": "argument holds"},
            {"model": "deepseek:v3", "family": "deepseek", "passed": True, "rationale": "ok"},
        ],
        verdicts=[
            {"target_id": VENUE, "level": "borderline", "gaps": ["3-seed ablation"], "confidence": "medium"}
        ],
    )
    q = svc.add_user_point("Sparse attention for long documents", hypothesis="It is faster.", method="Top-k")

    lib = Library.for_workspace(workspace)
    lib.add(_work("10.1000/close", "Close work", retracted=False), verification=_record("doi:10.1000/close"))
    lib.add(_work("10.1000/retracted", "Retracted work", retracted=True), verification=_record("doi:10.1000/retracted"))
    lib.add(_work("10.1000/maybe", "Unverified work"))

    exp = ExperimentService(workspace)
    good = exp.import_run(_run_folder(tmp_path / "runs", "r1"), title="Transfer sweep", point_id=p.id)
    bad = exp.import_run(
        _run_folder(tmp_path / "runs", "r2"), experiment_id=good.experiment.id, point_id=p.id
    )
    exp.mark_run(bad.run.id, "void", reason="leaked test split")

    questions = QuestionService(workspace)
    question = questions.ask(
        "Which molecule benchmark should the paper use?",
        "The card names none.",
        category="dataset",
        point_id=p.id,
        asked_by="explorer",
        actor=Actor.agent("explorer"),
    )
    # a third-party PDF in the workspace must never end up in a package
    (workspace.paths.references_pdf / "close.pdf").write_bytes(b"%PDF-1.7 third-party")
    return {
        "verified": svc.get(p.id),
        "queued": svc.get(q.id),
        "good_run": good.run.id,
        "void_run": bad.run.id,
        "question": question.id,
    }


def files_of(pack: Any) -> dict[str, bytes]:
    return pack.all_files()


def test_contents_and_manifest(workspace: Workspace, project: dict[str, Any]) -> None:
    pid, qid = project["verified"].id, project["queued"].id
    pack = build_writing_pack(workspace, [pid, qid], now=T0)
    files = files_of(pack)
    assert set(files) == {
        "manifest.json",
        "README.md",
        "outline.md",
        f"points/{pid}/card.md",
        f"points/{pid}/card.json",
        f"points/{qid}/card.md",
        f"points/{qid}/card.json",
        "references/references.json",
        "references/references.bib",
        "references/excluded.json",
        "evidence/runs.json",
        f"evidence/{project['good_run']}/run.json",
        f"evidence/{project['good_run']}/ledger.jsonl",
        "venue/requirements.md",
        "venue/profile.json",
    }
    manifest = PackManifest.model_validate_json(files["manifest.json"])
    assert manifest.format == PACK_FORMAT and manifest.version == PACK_VERSION
    assert manifest.created_at == T0 and manifest.workspace_id == workspace.id
    assert [(p.id, p.revision, p.verified) for p in manifest.points] == [
        (pid, project["verified"].revision, True),
        (qid, project["queued"].revision, False),
    ]
    assert manifest.venue is not None and manifest.venue.id == VENUE and manifest.venue.source == "target"
    assert manifest.skill is not None and manifest.skill.name == "paper-drafting" and manifest.skill.version
    assert manifest.paper_type == "empirical"  # a linked run makes it empirical
    # every other file is listed with its SHA-256
    listed = {f.path: f for f in manifest.files}
    assert set(listed) == set(files) - {"manifest.json"}
    for path, info in listed.items():
        assert info.sha256 == hashlib.sha256(files[path]).hexdigest() and info.bytes == len(files[path])
    assert [w.code for w in manifest.warnings if w.point_id == qid] == ["point_not_verified"]

    card = json.loads(files[f"points/{pid}/card.json"])
    assert card["hypothesis"].startswith("Pretraining") and card["verified"] is True
    assert card["scores"]["N"]["judges"][0]["rationale"] == "solid (openai)"
    assert card["venue_fit"][0]["gaps"] == ["3-seed ablation"]
    assert [r["passed"] for r in card["reasoning_reviews"]] == [True, True]
    assert card["open_questions"][0]["id"] == project["question"]
    assert card["runs"] == [project["good_run"]] and card["references"] == ["lovelace2024close"]
    assert card["resources"]["datasets"] == ["QM9"]
    md = files[f"points/{pid}/card.md"].decode()
    for text in (
        "Molecule property prediction lacks labels.",
        "First transfer from citation graphs to molecules.",
        "solid (openai)",
        "3-seed ablation",
        "argument holds",
        "negative transfer",
        "QM9",
        "Which molecule benchmark",
        project["good_run"],
        "[@lovelace2024close]",
    ):
        assert text in md, text
    assert "not acceptance probabilities" in md

    readme = files["README.md"].decode()
    assert "# Writing package: 2 research points" in readme
    assert "Verified (reasoning)" in readme and f"| {qid} |" in readme and "⚠" in readme
    assert "Which molecule benchmark" in readme
    assert project["queued"].status is PointStatus.UNVERIFIED  # manual verify mode
    assert t("papers.warning.point_not_verified", "en", point_id=qid, detail="Unverified") in readme
    outline = files["outline.md"].decode()
    assert "## Experiments" in outline and "paper-drafting skill (version 1)" in outline
    assert "[@lovelace2024close]" in outline and "negative transfer" in outline
    venue = files["venue/requirements.md"].decode()
    assert venue.startswith("# Requirements of ") and "## AI-use policy" in venue
    profile = json.loads(files["venue/profile.json"])
    assert profile["id"] == VENUE and "weights" not in profile and "field_provenance" not in profile


@pytest.mark.parametrize("locale", ["en", "zh-CN"])
def test_reasoning_check_in_writing_pack(workspace: Workspace, project: dict[str, Any], locale: str) -> None:
    workspace.save_config(patch_config(workspace.config, {"locale": {"agent_language": locale}}))
    pid = project["verified"].id
    svc = PointService(workspace)
    md, data = f"points/{pid}/card.md", f"points/{pid}/card.json"
    old = files_of(build_writing_pack(workspace, [pid], now=T0))
    votes = t("papers.readme.reviews", locale, passed=2, total=2)
    assert votes in old["README.md"].decode()
    assert t("points.status_label.verified_reasoning", locale) in old[md].decode()
    assert t("points.review.earlier_rule", locale) not in old[md].decode()
    assert "reasoning_check" not in json.loads(old[data])

    base = dict(kind="control", severity="fixable", raised_by=["openai"], state="todo")
    opinion = dict(model="third:checker", family="third", verdict="repairable",
                   reasoning="Budgets are unequal", repair="Equalize compute")
    check = dict(rule="defects-1", outcome="passed", card_digest=card_digest(svc.get(pid)), defects=[
        dict(base, id="D1", severity="fatal", statement="Unfair comparison", check=opinion),
        dict(base, id="D2", statement="Missing baseline", done=True),
        dict(base, id="D3", severity="fatal", kind="already_done", statement="Done before", note="work_not_listed"),
        dict(base, id="D4", severity="fatal", statement="Gain is false", state="undecided",
             check=dict(opinion, verdict="cannot_tell", repair="")),
    ])
    svc.update_fields(pid, {"reasoning_check": check})
    files = files_of(build_writing_pack(workspace, [pid], now=T0))
    card, readme, outline = (files[name].decode() for name in (md, "README.md", "outline.md"))
    assert json.loads(files[data])["reasoning_check"] == svc.get(pid).reasoning_check.model_dump(exclude_none=True)
    assert t("points.review.outcome.passed", locale, n=2) in card
    assert "Budgets are unequal" in card and "Equalize compute" in card and "[x] D2" in card
    assert "argument holds" in card and f"(openai): {t('points.view.rigor_pass', locale)}" not in card
    critique = card.split(t("papers.card.heading.critique", locale), 1)[1]
    assert "D1 Unfair comparison" in critique and "Missing baseline" not in critique
    heading, limits = (f"## {t(k, locale)}" for k in ("papers.outline.objections", "papers.outline.section.conclusion"))
    block, rest = outline.split(heading, 1)[1].split("\n## ", 1)
    assert t("papers.outline.objections_hint", locale) in block
    assert f"{pid} D1 — Unfair comparison" in block and "Equalize compute" in block
    assert t("points.review.disputed_repairable", locale) in block
    assert f"{pid} D3 — Done before" in block and t("points.review.note.work_not_listed", locale) in block
    unsettled = t("points.review.group.undecided", locale)
    assert t("papers.outline.objection_state", locale, point=pid, id="D4", state=unsettled, text="Gain is false") in block
    # no objection reads as a limitation the paper admits, and a ticked item is gone
    assert not any(text in rest for text in ("Unfair comparison", "Done before", "Gain is false"))
    assert "Missing baseline" not in outline and limits in "\n## " + rest
    assert t("points.status_label.verified_reasoning_checked", locale, n=2) in readme
    assert votes not in readme and t("papers.readme.runs", locale, count=1) in readme

    for item in ("D1", "D3"):
        svc.mark_fix(pid, item, True)
    svc.update_fields(pid, {"reasoning_check": {
        **svc.get(pid).reasoning_check.model_dump(), "defects": [
            d.model_dump() for d in svc.get(pid).reasoning_check.defects if d.id != "D4"
        ],
    }})
    done = files_of(build_writing_pack(workspace, [pid], now=T0))
    assert done["outline.md"] == old["outline.md"]
    assert "[x] D1" in done[md].decode()
    assert t("points.status_label.verified_reasoning_checked", locale, n=0) in done["README.md"].decode()


@pytest.mark.parametrize("change", ["revision", "edit"])
def test_card_changed_after_its_check_is_not_packed_as_verified(
    workspace: Workspace, project: dict[str, Any], change: str
) -> None:
    svc = PointService(workspace)
    point = svc.get(project["verified"].id)
    if change == "edit":
        point = svc.edit(point.id, {"hypothesis": "A different claim."}, expected_revision=point.revision)
        for locale, wrong in (("en", ("direction", "literature")), ("zh-CN", ("方向", "文献"))):
            text = t("papers.warning.point_stale", locale, point_id=point.id)
            assert not any(word in text for word in wrong)  # the card names the real reason
        card = files_of(build_writing_pack(workspace, [point.id], now=T0))[f"points/{point.id}/card.md"].decode()
        assert t("points.stale_reason.edited_after_verification", "en") in card
    else:
        svc.update_fields(point.id, {"revisions": [dict(ts=T0.isoformat())]})
    pack = build_writing_pack(workspace, [point.id], now=T0)
    assert "point_changed_unchecked" in [w.code for w in pack.manifest.warnings]
    assert pack.manifest.points[0].verified is False
    readme = files_of(pack)["README.md"].decode()
    assert f"{t('points.status_label.verified_revision_unchecked', 'en')} ⚠" in readme
    assert t("papers.warning.point_changed_unchecked", "en", point_id=point.id) in readme


def test_critique_and_ideation_models_include_checkers(workspace: Workspace) -> None:
    svc = PointService(workspace)
    pid = svc.create_candidate(title="Test", provenance={"models": ["author:1"]}).id
    svc.transition(pid, "enqueue")
    svc.transition(pid, "start_verify")
    defect = dict(kind="test_cannot_tell", severity="fatal", raised_by=["a"])
    checker = dict(model="b:checker", family="b")
    check = dict(rule="defects-1", outcome="failed", defects=[
        dict(defect, id="D1", statement="Identical arms", state="fatal", check=dict(checker, verdict="holds")),
        dict(defect, id="D2", statement="No variation", state="undecided", check=dict(checker, verdict="cannot_tell")),
    ])
    svc.finish_verification(
        pid, "rejected", evidence_type="reasoning", reasoning_check=check,
        reasoning_reviews=[dict(model="a:1", family="a", passed=False)],
    )
    card = files_of(build_writing_pack(workspace, [pid], now=T0))[f"points/{pid}/card.md"].decode()
    assert t("points.review.outcome.failed", "en") in card
    critique = card.split(t("papers.card.heading.critique", "en"), 1)[1]
    assert "Fatal — D1 Identical arms" in critique and "Possibly fatal, not settled — D2 No variation" in critique
    historical = dict(check, defects=[dict(check["defects"][0], check=dict(model="c:old", family="c", verdict="holds"))])
    svc.update_fields(pid, {"revisions": [dict(ts=T0.isoformat(), check=historical)]})
    toml = PaperToml(id="W0001", title="Test", points=[pid])
    assert PaperService(workspace)._ideation_models(toml) == ["author:1", "a:1", "b:checker", "c:old"]


def test_reference_and_run_exclusion(workspace: Workspace, project: dict[str, Any]) -> None:
    pack = build_writing_pack(workspace, [project["verified"].id], now=T0)
    files = files_of(pack)
    refs = json.loads(files["references/references.json"])
    assert [r["id"] for r in refs] == ["lovelace2024close"]
    record = refs[0]["custom"]["orange"]["verification"]
    assert record["verified"] is True and record["work_key"] == "doi:10.1000/close"
    bib = files["references/references.bib"].decode()
    assert "lovelace2024close" in bib and "retracted" not in bib.lower().split("%")[-1]
    assert "Retracted work" not in bib and "Unverified work" not in bib
    excluded = {(e.get("citekey"), e.get("key"), e["reason"]) for e in json.loads(files["references/excluded.json"])}
    assert ("lovelace2024retracted", "doi:10.1000/retracted", "retracted") in excluded
    assert ("lovelace2024unverified", "doi:10.1000/maybe", "unverified") in excluded
    assert (None, "doi:10.1000/missing", "not_in_library") in excluded
    manifest = pack.manifest
    assert manifest.references.included == ["lovelace2024close"]
    assert manifest.runs.included == [project["good_run"]]
    assert [(r.id, r.reason) for r in manifest.runs.excluded] == [(project["void_run"], "void")]
    runs = json.loads(files["evidence/runs.json"])
    assert [r["id"] for r in runs["included"]] == [project["good_run"]]
    assert runs["excluded"] == [{"id": project["void_run"], "point_id": project["verified"].id, "reason": "void"}]
    assert not any(project["void_run"] in path for path in files)
    ledger = [json.loads(line) for line in files[f"evidence/{project['good_run']}/ledger.jsonl"].splitlines()]
    assert {e["name"]: e["value"] for e in ledger} == {"acc": 0.81, "loss": 0.2}
    stored = ExperimentService(workspace).run_dir(project["good_run"]) / "run.json"
    assert files[f"evidence/{project['good_run']}/run.json"] == stored.read_bytes()
    # never third-party PDFs, full texts or run artifacts
    assert not any(p.endswith(".pdf") or "artifacts" in p or "r1.txt" in p for p in files)


def test_fetched_full_texts_are_not_packed(workspace: Workspace, project: dict[str, Any]) -> None:
    """``orange ref fetch`` links the full text in ``custom.orange.fulltext``: third-party text that stays
    on this computer, so neither the files nor the link enter the package; nothing else changes."""
    before = files_of(build_writing_pack(workspace, [project["verified"].id], now=T0))
    lib = Library.for_workspace(workspace)
    parsed = workspace.paths.references_parsed
    parsed.mkdir(parents=True, exist_ok=True)
    (parsed / "lovelace2024close.md").write_text("# Close work\n\nThird-party text.\n", encoding="utf-8")
    lib.set_fulltext(
        "lovelace2024close",
        {"origin": "oa_pdf", "parsed": "references/parsed/lovelace2024close.md", "pdf": None},
    )
    after = files_of(build_writing_pack(workspace, [project["verified"].id], now=T0))
    refs = json.loads(after["references/references.json"])
    assert "fulltext" not in refs[0]["custom"]["orange"]
    assert not any("Third-party text" in data.decode("utf-8", "ignore") for data in after.values())
    changed = {name for name in after if after[name] != before.get(name)}
    assert changed <= {"references/references.json", "manifest.json"}
    before_refs = json.loads(before["references/references.json"])
    for item in (*before_refs, *refs):
        meta = item["custom"]["orange"]
        for name in ("revision", "updated_at"):
            meta.pop(name, None)
    assert refs == before_refs


def test_same_inputs_give_the_same_files(workspace: Workspace, project: dict[str, Any], tmp_path: Path) -> None:
    ids = [project["verified"].id, project["queued"].id]
    a = files_of(build_writing_pack(workspace, ids, now=T0))
    b = files_of(build_writing_pack(workspace, ids, now=T1))
    assert set(a) == set(b)
    assert {k for k in a if a[k] != b[k]} == {"manifest.json"}
    ma, mb = json.loads(a["manifest.json"]), json.loads(b["manifest.json"])
    assert ma.pop("created_at") != mb.pop("created_at")
    assert ma == mb
    # zips: identical bytes for identical content (fixed member times), one top folder
    pack = build_writing_pack(workspace, ids, now=T0)
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    _, first = export_writing_pack(workspace, ids, out=tmp_path / "a" / "pack.zip", as_zip=True, now=T0)
    _, second = export_writing_pack(workspace, ids, out=tmp_path / "b" / "pack.zip", as_zip=True, now=T0)
    assert first.path.read_bytes() == second.path.read_bytes()
    names = zipfile.ZipFile(io.BytesIO(first.path.read_bytes())).namelist()
    assert all(n.startswith("pack/") for n in names) and "pack/manifest.json" in names
    assert len(names) == len(pack.all_files())


def test_unknown_points_are_refused_and_limits(workspace: Workspace, project: dict[str, Any]) -> None:
    with pytest.raises(PointNotFound) as info:
        build_writing_pack(workspace, [project["verified"].id, "P0099"])
    assert info.value.code == "point.not_found" and info.value.details == {"point_id": "P0099"}
    with pytest.raises(PackNoPoints):
        build_writing_pack(workspace, [])
    with pytest.raises(PackTooManyPoints):
        build_writing_pack(workspace, [f"P{i:04d}" for i in range(1, 30)])
    with pytest.raises(VenueNotFound):
        build_writing_pack(workspace, [project["verified"].id], venue="tier/no-such-profile")
    # ids are normalised and de-duplicated
    pack = build_writing_pack(workspace, ["p1", "1", "P0001"], now=T0)
    assert [p.id for p in pack.manifest.points] == ["P0001"]


def test_venue_choice(workspace: Workspace, project: dict[str, Any]) -> None:
    pid = project["verified"].id
    chosen = build_writing_pack(workspace, [pid], venue="venue/iclr", now=T0)
    assert chosen.manifest.venue is not None and chosen.manifest.venue.id == "venue/iclr"
    assert chosen.manifest.venue.source == "option"
    assert "9 pages" in chosen.files["venue/requirements.md"].decode()
    cfg = workspace.config.model_copy(deep=True)
    cfg.venues.targets = []
    workspace.save_config(cfg)
    none = build_writing_pack(workspace, [pid], now=T0)
    assert none.manifest.venue is None and "venue/requirements.md" not in none.files
    assert "no_venue" in [w.code for w in none.manifest.warnings]
    assert "## AI-use disclosure" in none.files["outline.md"].decode()


def test_theoretical_paper_type(workspace: Workspace) -> None:
    svc = PointService(workspace)
    p = svc.add_user_point("A bound for sparse attention", hypothesis="The error is O(1/k).", method="Proof")
    pack = build_writing_pack(workspace, [p.id], now=T0)
    assert pack.manifest.paper_type == "theoretical"
    outline = pack.files["outline.md"].decode()
    assert "## Analysis and argument" in outline and "## Experiments" not in outline
    assert "no_references" in [w.code for w in pack.manifest.warnings]


def test_chinese_agent_language(workspace: Workspace, project: dict[str, Any]) -> None:
    workspace.save_config(patch_config(workspace.config, {"locale": {"agent_language": "zh-CN"}}))
    pack = build_writing_pack(workspace, [project["verified"].id], now=T0)
    readme = pack.files["README.md"].decode()
    assert readme.startswith("# 写作包：Graph transfer for molecules")
    assert "## 如实说明" in readme and "## 怎么用" in readme
    assert "## 证据要求" in pack.files["venue/requirements.md"].decode()
    assert "## 实验" in pack.files["outline.md"].decode()
    assert "## 批评意见" in pack.files[f"points/{project['verified'].id}/card.md"].decode()
    assert pack.manifest.language == "zh-CN"


def test_destinations(workspace: Workspace, project: dict[str, Any], tmp_path: Path) -> None:
    pid = project["verified"].id
    pack, result = export_writing_pack(workspace, [pid], now=T0)
    assert result.path.parent == packs_dir(workspace).resolve() and result.path.is_dir()
    assert result.path.name == f"writing-pack-{pid}-20261128-120000"
    assert (result.path / "manifest.json").read_bytes() == pack.manifest_bytes()
    assert "papers/packs/" in workspace.paths.gitignore.read_text(encoding="utf-8")
    with pytest.raises(PackDestinationExists):
        export_writing_pack(workspace, [pid], now=T0)
    # a zip in papers/packs can be found for download; other names cannot
    _, zipped = export_writing_pack(workspace, [pid], as_zip=True, now=T0)
    assert find_pack(workspace, zipped.path.name) == zipped.path
    for bad in ("../x.zip", result.path.name, "writing-pack-x.txt", "other.zip"):
        with pytest.raises(PackNotFound):
            find_pack(workspace, bad)
    # an existing folder receives the package inside it
    target = tmp_path / "exports"
    target.mkdir()
    _, inside = export_writing_pack(workspace, [pid], out=target, now=T0)
    assert inside.path.parent == target.resolve()
    with pytest.raises(PackDestinationInvalid) as info:
        resolve_destination(workspace, "relative/dir", "writing-pack-x", as_zip=False)
    assert info.value.details["reason"] == "not_absolute"
    with pytest.raises(PackDestinationInvalid) as info:
        resolve_destination(workspace, tmp_path / "missing" / "x", "writing-pack-x", as_zip=False)
    assert info.value.details["reason"] == "parent_missing"
    with pytest.raises(PackDestinationInvalid) as info:
        resolve_destination(workspace, workspace.paths.dot_orange, "writing-pack-x", as_zip=False)
    assert info.value.details["reason"] == "internal"
    with pytest.raises(PackDestinationInvalid):
        resolve_destination(workspace, workspace.paths.cache_dir / "x.zip", "writing-pack-x", as_zip=True)
    # nothing temporary is left next to the results
    assert not [p for p in target.iterdir() if p.name.startswith(".")]


def test_error_messages_are_localized() -> None:
    for code, args in (
        ("papers.no_points", {}),
        ("papers.too_many_points", {"max": 20}),
        ("papers.destination_invalid", {"reason": "internal", "path": "/x"}),
        ("papers.destination_exists", {"path": "/x"}),
        ("papers.write_failed", {"reason": "no_space", "path": "/x"}),
        ("papers.pack_not_found", {"name": "x.zip"}),
    ):
        for locale in ("en", "zh-CN"):
            text = t(f"errors.{code}", locale, **args)
            assert text != f"errors.{code}" and "{" not in text


def _runs_index(files: dict[str, bytes]) -> dict[str, dict[str, Any]]:
    return {r["id"]: r for r in json.loads(files["evidence/runs.json"])["included"]}


def test_run_json_links_are_never_followed(workspace: Workspace, project: dict[str, Any], tmp_path: Path) -> None:
    """Plan §5.17 item 6: a run.json committed as a link to a file outside the workspace (or a run
    folder that is such a link) must not carry that file into a package meant to be shared."""
    pid, run_id = project["verified"].id, project["good_run"]
    secret = tmp_path / "outside" / "id_ed25519"
    secret.parent.mkdir()
    secret.write_bytes(b"TOP-SECRET-OUTSIDE-WORKSPACE")
    record = ExperimentService(workspace).run_dir(run_id) / "run.json"
    original = record.read_bytes()
    record.unlink()
    record.symlink_to(secret)

    def check(problem: str) -> None:
        pack = build_writing_pack(workspace, [pid], now=T0)
        files = files_of(pack)
        assert not any(b"TOP-SECRET" in data for data in files.values())
        assert f"evidence/{run_id}/run.json" not in files
        assert f"evidence/{run_id}/ledger.jsonl" in files  # the ledger entries are still evidence
        entry = _runs_index(files)[run_id]
        assert entry["run_json"] is False and entry["run_json_problem"] == problem
        assert {"code": "run_json_unreadable", "point_id": pid, "detail": run_id} in [
            w.model_dump(exclude_none=True) for w in pack.manifest.warnings
        ]
        assert t("papers.warning.run_json_unreadable", "en", point_id=pid, detail=run_id) in files["README.md"].decode()

    check("link")
    # a link to a file inside the workspace is refused too (only regular files are copied)
    inside = workspace.root / "notes.json"
    inside.write_bytes(original)
    record.unlink()
    record.symlink_to(inside)
    check("link")
    # a regular file that is not a run record (e.g. a pasted secret) is not copied either
    record.unlink()
    record.write_bytes(b"TOP-SECRET-OUTSIDE-WORKSPACE")
    check("invalid")
    # a run folder that links outside the workspace: no PermissionDenied, the run.json is left out
    record.write_bytes(original)
    folder = record.parent
    moved = tmp_path / "outside" / "run-folder"
    shutil.move(str(folder), moved)
    (moved / "run.json").write_bytes(b"TOP-SECRET-OUTSIDE-WORKSPACE")
    os.symlink(moved, folder, target_is_directory=True)
    check("outside_workspace")
    # a missing run.json
    folder.unlink()
    shutil.move(str(moved), folder)
    (folder / "run.json").unlink()
    check("missing")
    # and a valid regular file is copied byte for byte again
    (folder / "run.json").write_bytes(original)
    files = files_of(build_writing_pack(workspace, [pid], now=T0))
    assert files[f"evidence/{run_id}/run.json"] == original
    assert "run_json_problem" not in _runs_index(files)[run_id]


def test_retraction_unknown_and_concerns_are_flagged(workspace: Workspace, project: dict[str, Any]) -> None:
    pid = project["verified"].id
    lib = Library.for_workspace(workspace)
    # the point names doi:10.1000/missing: in the library now, with an expression of concern
    concern = VerificationIssue(code=IssueCode.EXPRESSION_OF_CONCERN, blocking=False, details={"notice": ""})
    lib.add(
        _work("10.1000/missing", "Concerning work", retracted=False),
        verification=_record("doi:10.1000/missing", issues=(concern,)),
    )
    # a DOI no service knows (non-blocking retraction_unchecked) and a preprint without a DOI
    unknown = VerificationIssue(
        code=IssueCode.RETRACTION_UNCHECKED, blocking=False, details={"reason": "unknown", "code": ""}
    )
    lib.add(_work("10.1000/obscure", "Obscure work"), verification=_record("doi:10.1000/obscure", issues=(unknown,)))
    lib.add(_work(None, "Preprint work", arxiv="2301.00001"), verification=_record("arxiv:2301.00001"))
    pack = build_writing_pack(workspace, [pid], now=T0)
    files = files_of(pack)
    refs = pack.manifest.references
    assert refs.included == ["lovelace2024close", "lovelace2024concerning", "lovelace2024obscure", "lovelace2024preprint"]
    assert refs.retraction_unknown == ["lovelace2024obscure", "lovelace2024preprint"]
    assert refs.concerns == ["lovelace2024concerning"]
    codes = {w.code: w.detail for w in pack.manifest.warnings}
    assert codes["reference_retraction_unknown"] == "lovelace2024obscure, lovelace2024preprint"
    assert codes["reference_concern"] == "lovelace2024concerning"
    card = json.loads(files[f"points/{pid}/card.json"])
    assert card["references"] == ["lovelace2024close", "lovelace2024concerning"]
    assert card["references_concern"] == ["lovelace2024concerning"] and card["references_retraction_unknown"] == []
    md = files[f"points/{pid}/card.md"].decode()
    assert "**Expression of concern:** [@lovelace2024concerning]" in md
    readme = files["README.md"].decode()
    assert "not known to be retracted" in readme and "lovelace2024obscure, lovelace2024preprint" in readme
    bib = files["references/references.bib"].decode()
    assert "not known to be retracted" in bib.split("@")[0]
    # a checked, clean entry is not flagged
    clean = build_writing_pack(workspace, [project["queued"].id], now=T0).manifest.references
    assert "lovelace2024close" not in clean.retraction_unknown + clean.concerns
    zh = patch_config(workspace.config, {"locale": {"agent_language": "zh-CN"}})
    workspace.save_config(zh)
    readme_zh = build_writing_pack(workspace, [pid], now=T0).files["README.md"].decode()
    assert "没有撤稿记录" in readme_zh and "编辑部关注声明" in readme_zh


def test_user_input_paths_stay_out_of_the_package(workspace: Workspace) -> None:
    svc = PointService(workspace)
    p = svc.add_user_point(
        "Sparse attention for long documents",
        papers=["/Users/alice/Downloads/smith2023.pdf", "10.1000/Close", "https://arxiv.org/abs/2301.00001v2"],
    )
    files = files_of(build_writing_pack(workspace, [p.id], now=T0))
    inputs = json.loads(files[f"points/{p.id}/card.json"])["user_inputs"]
    assert inputs["papers"] == ["doi:10.1000/close", "arxiv:2301.00001"] and inputs["papers_omitted"] == 1
    assert not any(b"alice" in data or b"Downloads" in data for data in files.values())


def test_export_date_only_changes_outdated_venue_data(workspace: Workspace, project: dict[str, Any]) -> None:
    """The documented determinism contract: same state, export days on either side of a profile
    field's expiry date → only README.md, venue/requirements.md and the manifest differ."""
    ids = [project["verified"].id]
    before = build_writing_pack(workspace, ids, now=T0)
    after = build_writing_pack(workspace, ids, now=datetime(2028, 1, 1, 9, 0, tzinfo=UTC))
    assert before.manifest.venue is not None and before.manifest.venue.outdated == []
    assert after.manifest.venue is not None and after.manifest.venue.outdated == ["systems.ccf"]
    a, b = files_of(before), files_of(after)
    assert {k for k in a if a[k] != b[k]} == {"README.md", "venue/requirements.md", "manifest.json"}
    assert ("venue_data_outdated", "systems.ccf") in [(w.code, w.detail) for w in after.manifest.warnings]


def test_every_warning_is_localized() -> None:
    codes = (
        "point_not_verified",
        "point_changed_unchecked",
        "point_stale",
        "point_needs_input",
        "no_venue",
        "venue_data_outdated",
        "no_references",
        "reference_retraction_unknown",
        "reference_concern",
        "run_provenance_partial",
        "run_json_unreadable",
    )
    for code in codes:
        for locale in ("en", "zh-CN"):
            text = t(f"papers.warning.{code}", locale, point_id="P0001", detail="x")
            assert text != f"papers.warning.{code}" and "{" not in text


def test_read_only_pack_refused_in_workspace_allowed_outside(
    workspace: Workspace, project: dict[str, Any], tmp_path: Path
) -> None:
    gitignore = workspace.root / ".gitignore"
    before = gitignore.read_bytes() if gitignore.exists() else None
    workspace.read_only = True
    workspace.events.read_only = True
    with pytest.raises(ReadOnlyWorkspace):
        export_writing_pack(workspace, [project["verified"].id])
    outside = tmp_path / "outside"
    outside.mkdir()
    _pack, result = export_writing_pack(workspace, [project["verified"].id], out=outside)
    assert result.path.parent == outside
    assert (gitignore.read_bytes() if gitignore.exists() else None) == before


def test_an_own_venue_in_a_writing_package(workspace: Workspace, project: dict[str, Any]) -> None:
    """An own tier with a rating system of its own is a venue of a package like a built-in one."""
    folder = workspace.root / ".orange" / "venues"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "tier.yaml").write_text(
        "id: tier/school-a\nkind: tier\nprofile_version: '1'\nname: School list A\nvenue_type: journal\n"
        "discipline: cs\ndefault_confidence: low\nscope: {summary: Journals of the school list.}\n"
        "disclaimer: {en: Own list.}\nsystems: {school_list: {tier: A}}\n",
        encoding="utf-8",
    )
    pack = build_writing_pack(workspace, [project["verified"].id], venue="tier/school-a", now=T0)
    assert pack.manifest.venue is not None and pack.manifest.venue.id == "tier/school-a"
    assert "School list A" in pack.files["venue/requirements.md"].decode()
    assert json.loads(pack.files["venue/profile.json"])["id"] == "tier/school-a"
