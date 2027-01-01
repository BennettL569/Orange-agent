"""The writing job end to end in DEMO mode through the HTTP API, on DBOS (``docs/dev/WRITING.md``
part 2): start → blocking outline question (nothing drafted) → confirm through the outline route →
sections, references, build → paper built with a PDF (when TeX Live is installed) → accept a proposed
reference. Also: a second writing job of the paper is refused, refusals before a job exists, and a
server restart while the job waits for the outline confirmation."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from dbos import DBOS

pytest.importorskip("orange_core.papers.writing")


def _events(root: Path) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for path in sorted((root / ".orange" / "events").glob("*.jsonl")):
        out += [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return out


async def _paper(server: Any, ws: str, tmp_path: Path) -> str:
    """A point with a for-paper run (ledger values) and a paper on it."""
    from orange_core.events import Actor
    from orange_core.experiments import ExperimentService

    ows = server.ows(ws)
    point = ows.points.add_user_point(
        "Graph transfer for molecules", hypothesis="It transfers.", method="GIN"
    )
    folder = tmp_path / "run-a"
    folder.mkdir()
    (folder / "run.json").write_text(
        json.dumps({"seed": 3, "commit": "0" * 40, "started_at": "2026-11-27T10:00:00Z", "exit_code": 0}),
        encoding="utf-8",
    )
    (folder / "metrics.json").write_text(json.dumps({"acc": 0.8134}), encoding="utf-8")
    exp = ExperimentService(ows.workspace)
    outcome = exp.import_run(folder, title="Sweep", point_id=point.id)
    exp.mark_run(outcome.run.id, "for_paper", actor=Actor.user())
    r = await server.client.post(
        f"/api/workspaces/{ws}/papers",
        json={"title": "Graph transfer for molecules", "points": [point.id], "authors": [{"name": "Ada Lovelace"}],
              "keywords": ["graph neural networks"]},
    )  # fmt: skip
    assert r.status_code == 201, r.text
    return r.json()["id"]


@pytest.mark.uses_tex
async def test_write_job_end_to_end_in_demo_mode(demo_server: Any, tmp_path: Path) -> None:
    ws = await demo_server.new_workspace()
    pid = await _paper(demo_server, ws, tmp_path)
    r = await demo_server.client.post(f"/api/workspaces/{ws}/papers/{pid}/write", json={})
    assert r.status_code == 202, r.text
    job = r.json()
    assert job["kind"] == "write" and job["params"]["paper_id"] == pid
    jid = job["id"]
    # one writing job per paper
    r = await demo_server.client.post(f"/api/workspaces/{ws}/papers/{pid}/write", json={})
    assert r.status_code == 409 and r.json()["error"]["code"] == "papers.writing_running"

    q = await demo_server.wait_question(ws, limit_s=30)
    waiting = await demo_server.wait_state(ws, jid, "waiting_input", limit_s=30)
    assert q["blocking"] is True and q["stage"] == f"paper_outline:{pid}"
    assert waiting["progress"]["phase"] == "waiting"
    r = await demo_server.client.get(f"/api/workspaces/{ws}/papers/{pid}/outline")
    view = r.json()
    assert (
        view["status"] == "outline_pending" and view["question_id"] == q["id"] and "## " in view["markdown"]
    )
    paper = (await demo_server.client.get(f"/api/workspaces/{ws}/papers/{pid}")).json()
    assert paper["sections_written"] == []  # nothing is drafted before the confirmation

    r = await demo_server.client.post(
        f"/api/workspaces/{ws}/papers/{pid}/outline", json={"action": "confirm"}
    )
    assert r.status_code == 200, r.text
    assert r.json()["confirmed"] is True and r.json()["answered_question"] == q["id"]
    final = await demo_server.wait_state(ws, jid, "completed", "failed", "paused", "cancelled", limit_s=90)
    assert final["state"] == "completed", final
    assert final["has_report"] is True and final["progress"]["phase"] == "done"
    r = await demo_server.client.get(f"/api/workspaces/{ws}/jobs/{jid}/report")
    assert r.status_code == 200 and pid in r.text
    done = await demo_server.wait_job(ws, jid, lambda j: j.get("receipt") is not None)
    receipt = done["receipt"]
    print("RECEIPT:", json.dumps(receipt, indent=2))
    assert receipt["passed"] is True, receipt
    assert {c["id"] for c in receipt["criteria"]} == {
        "outline_confirmed",
        "sections_written",
        "build_attempted",
        "within_budget",
    }
    by_id = {c["id"]: c for c in receipt["criteria"]}
    assert by_id["outline_confirmed"]["status"] == "passed"
    assert by_id["sections_written"]["status"] == "passed"
    assert by_id["within_budget"]["status"] in ("passed", "not_applicable")

    paper = (await demo_server.client.get(f"/api/workspaces/{ws}/papers/{pid}")).json()
    assert set(paper["sections_written"]) == set(paper["toml"]["sections"])
    assert paper["ai_use_entries"] >= len(paper["toml"]["sections"]) + 1
    lint = (await demo_server.client.post(f"/api/workspaces/{ws}/papers/{pid}/lint-numbers")).json()
    cite = (await demo_server.client.post(f"/api/workspaces/{ws}/papers/{pid}/cite-check")).json()
    assert lint["ok"] and cite["ok"] and cite["bib_keys"]
    if paper.get("last_build"):
        assert by_id["build_attempted"]["status"] == "passed", by_id["build_attempted"]
        assert paper["status"] == "built" and paper["last_build"]["ok"] is True
        r = await demo_server.client.get(f"/api/workspaces/{ws}/papers/{pid}/pdf")
        assert r.status_code == 200 and r.content.startswith(b"%PDF")
    else:
        assert by_id["build_attempted"]["status"] == "not_applicable", by_id["build_attempted"]
        assert by_id["build_attempted"]["evidence"]["reason"] == "no_tex", by_id["build_attempted"]

    refs = (await demo_server.client.get(f"/api/workspaces/{ws}/papers/{pid}/references")).json()["items"]
    assert refs and refs[0]["status"] == "pending"
    r = await demo_server.client.post(
        f"/api/workspaces/{ws}/papers/{pid}/references/{refs[0]['id']}/accept", json={}
    )
    assert r.status_code == 200 and r.json()["citable"] is True
    r = await demo_server.client.post(f"/api/workspaces/{ws}/papers/{pid}/references/{refs[0]['id']}/dismiss")
    assert r.status_code == 409 and r.json()["error"]["code"] == "papers.reference_proposal_closed"

    events = _events(Path(demo_server.ows(ws).workspace.root))
    idems = Counter(e["idem"] for e in events if e.get("idem"))
    assert not [k for k, n in idems.items() if n > 1]


async def test_write_job_passes_receipt_without_tex_engine(
    demo_server: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orange_core.papers.errors import TexEngineNotFound

    monkeypatch.setattr(
        "orange_core.papers.service.discover_engine",
        lambda *a, **kw: (_ for _ in ()).throw(
            TexEngineNotFound("no TeX engine for testing", details={"tried": [], "engine": "auto"})
        ),
    )
    # also patch engine_report so doctor does not discover TeX while the job runs
    monkeypatch.setattr(
        "orange_core.papers.engine.engine_report",
        lambda *a, **kw: {
            "engines": [
                {"kind": "texlive", "available": False},
                {"kind": "docker", "available": False},
                {"kind": "tectonic", "available": False},
            ],
            "auto": {"pdflatex": None, "xelatex": None},
            "usable": [],
            "image": None,
            "warnings": [],
        },
    )
    ws = await demo_server.new_workspace()
    pid = await _paper(demo_server, ws, tmp_path)
    r = await demo_server.client.post(f"/api/workspaces/{ws}/papers/{pid}/write", json={})
    assert r.status_code == 202, r.text
    job = r.json()
    assert job["kind"] == "write" and job["params"]["paper_id"] == pid
    jid = job["id"]
    await demo_server.wait_question(ws, limit_s=30)
    await demo_server.wait_state(ws, jid, "waiting_input", limit_s=30)
    r = await demo_server.client.post(
        f"/api/workspaces/{ws}/papers/{pid}/outline", json={"action": "confirm"}
    )
    assert r.status_code == 200 and r.json()["confirmed"] is True
    final = await demo_server.wait_state(ws, jid, "completed", "failed", "paused", "cancelled", limit_s=90)
    assert final["state"] == "completed", final
    assert final["progress"]["phase"] == "done"
    assert final["progress"].get("no_tex") is True
    done = await demo_server.wait_job(ws, jid, lambda j: j.get("receipt") is not None)
    receipt = done["receipt"]
    print("RECEIPT (no-tex):", json.dumps(receipt, indent=2))
    assert receipt["passed"] is True, receipt
    by_id = {c["id"]: c for c in receipt["criteria"]}
    assert by_id["outline_confirmed"]["status"] == "passed"
    assert by_id["sections_written"]["status"] == "passed"
    assert by_id["within_budget"]["status"] in ("passed", "not_applicable")
    assert by_id["build_attempted"]["status"] == "not_applicable", by_id["build_attempted"]
    assert by_id["build_attempted"]["evidence"]["reason"] == "no_tex"
    assert by_id["build_attempted"]["evidence"]["build"] is None
    paper = (await demo_server.client.get(f"/api/workspaces/{ws}/papers/{pid}")).json()
    assert paper.get("last_build") is None
    r = await demo_server.client.get(f"/api/workspaces/{ws}/papers/{pid}/pdf")
    assert r.status_code != 200
    report = (await demo_server.client.get(f"/api/workspaces/{ws}/jobs/{jid}/report")).text
    assert "papers.writing.report.no_tex" in report or "TeX" in report


async def test_write_refusals_before_a_job_exists(demo_server: Any, tmp_path: Path) -> None:
    ws = await demo_server.new_workspace()
    r = await demo_server.client.post(f"/api/workspaces/{ws}/papers/W0042/write", json={})
    assert r.status_code == 404 and r.json()["error"]["code"] == "papers.not_found"
    pid = await _paper(demo_server, ws, tmp_path)
    r = await demo_server.client.post(f"/api/workspaces/{ws}/papers/{pid}/write", json={"sections": ["nope"]})
    assert r.status_code == 422 and r.json()["error"]["code"] == "papers.section_invalid"
    r = await demo_server.client.post(f"/api/workspaces/{ws}/papers/{pid}/mark", json={"action": "cancel"})
    assert r.status_code == 200
    r = await demo_server.client.post(f"/api/workspaces/{ws}/papers/{pid}/write", json={})
    assert r.status_code == 409 and r.json()["error"]["code"] == "papers.invalid_transition"
    r = await demo_server.client.post(f"/api/workspaces/{ws}/papers/{pid}/outline", json={"action": "revise"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "papers.outline_not_pending"
    jobs = (await demo_server.client.get(f"/api/workspaces/{ws}/jobs", params={"kind": "write"})).json()[
        "items"
    ]
    assert jobs == []


@pytest.mark.uses_tex
async def test_a_revision_request_through_the_inbox_and_a_restart_while_waiting(
    server_factory: Any, tmp_path: Path
) -> None:
    async with server_factory.serve(demo=True) as server:
        ws = await server.new_workspace()
        pid = await _paper(server, ws, tmp_path)
        jid = (await server.client.post(f"/api/workspaces/{ws}/papers/{pid}/write", json={})).json()["id"]
        q1 = await server.wait_question(ws, limit_s=30)
        await server.wait_state(ws, jid, "waiting_input", limit_s=30)
        # a change request through the inbox: the outliner proposes again, a new question is asked
        r = await server.client.post(
            f"/api/workspaces/{ws}/questions/{q1['id']}/answer",
            json={"answer": "Shorter related work, please", "option_index": 1},
        )
        assert r.status_code == 200, r.text

        async def second_question() -> dict[str, Any]:
            for _ in range(300):
                qs = [q for q in await server.open_questions(ws) if q["id"] != q1["id"]]
                if qs:
                    return qs[0]
                import asyncio

                await asyncio.sleep(0.05)
            raise AssertionError("no second outline question")

        q2 = await second_question()
        await server.wait_state(ws, jid, "waiting_input", limit_s=30)
    # restart while waiting: the recovered run continues once the outline is confirmed (via mark)
    async with server_factory.serve(demo=True) as server2:
        r = await server2.client.post(
            f"/api/workspaces/{ws}/papers/{pid}/mark", json={"action": "confirm_outline"}
        )
        assert r.status_code == 200, r.text
        final = await server2.wait_state(ws, jid, "completed", "failed", "paused", "cancelled", limit_s=90)
        assert final["state"] == "completed", final
        assert final["workflow_id"] == f"{ws}:{jid}:1"  # the same run, recovered (no second attempt)
        questions = {q["id"]: q for q in (await server2.client.get(f"/api/workspaces/{ws}/questions", params={"status": "all"})).json()["items"]}  # fmt: skip
        assert questions[q2["id"]]["status"] == "answered" and questions[q1["id"]]["option_index"] == 1
        steps = [s["function_name"] for s in await DBOS.list_workflow_steps_async(f"{ws}:{jid}:1")]
        named = [s for s in steps if not s.startswith("DBOS.") and s not in ("clock:now", "control:check")]
        assert len(named) == len(set(named)), "no step is recorded twice"
        entries = [json.loads(line) for line in (Path(server2.ows(ws).workspace.root) / server2.ows(ws).papers.get(pid).dir / "ai-use.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]  # fmt: skip
        assert [e["action"] for e in entries if e["target"] == "outline"] == ["generated", "revised"]


async def test_cancel_and_pause_while_the_outline_question_waits(demo_server: Any, tmp_path: Path) -> None:
    """The server stops a waiting run itself (the pipeline's own handlers never run): a cancelled
    writing job still gets its report and a final progress (phase ``done``); a paused one keeps its
    question and, resumed, waits on it again."""
    ws = await demo_server.new_workspace()
    pid = await _paper(demo_server, ws, tmp_path)
    jid = (await demo_server.client.post(f"/api/workspaces/{ws}/papers/{pid}/write", json={})).json()["id"]
    q = await demo_server.wait_question(ws, limit_s=30)
    await demo_server.wait_state(ws, jid, "waiting_input", limit_s=30)
    r = await demo_server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/pause")
    assert r.status_code in (200, 202), r.text
    paused = await demo_server.wait_state(ws, jid, "paused", limit_s=30)
    assert paused["state"] == "paused"
    assert [x["id"] for x in await demo_server.open_questions(ws)] == [q["id"]]  # the question stays
    r = await demo_server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/resume")
    assert r.status_code in (200, 202), r.text
    await demo_server.wait_state(ws, jid, "waiting_input", limit_s=30)
    assert [x["id"] for x in await demo_server.open_questions(ws)] == [q["id"]]  # asked once, joined again
    r = await demo_server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/cancel")
    assert r.status_code in (200, 202), r.text
    final = await demo_server.wait_state(ws, jid, "cancelled", limit_s=30)
    assert final["has_report"] is True and final["progress"]["phase"] == "done", final
    r = await demo_server.client.get(f"/api/workspaces/{ws}/jobs/{jid}/report")
    assert r.status_code == 200 and pid in r.text
    paper = (await demo_server.client.get(f"/api/workspaces/{ws}/papers/{pid}")).json()
    assert paper["sections_written"] == []  # nothing was drafted


def _job_sequence(events: list[dict[str, Any]], jid: str) -> list[tuple[str, str | None]]:
    """``(type, state / phase / kind)`` of the job's state changes, progress and report events."""
    out: list[tuple[str, str | None]] = []
    for e in events:
        data = e.get("data") or {}
        if e["type"] == "job.state_changed" and e.get("subject") == jid:
            out.append(("state", data.get("to")))
        elif e["type"] == "job.progress" and e.get("subject") == jid:
            out.append(("progress", (data.get("progress") or {}).get("phase")))
        elif e["type"] == "report.generated" and e.get("subject") == jid:
            out.append(("report", data.get("kind")))
    return out


@pytest.mark.uses_tex
async def test_a_confirmation_with_a_change_note_is_a_change_request(
    demo_server: Any, tmp_path: Path
) -> None:
    """``POST …/outline {action: confirm, note}`` reads the answer as the inbox does: a note that is not a
    plain confirmation word asks for changes, so the outline is not confirmed and the job revises it
    (nothing is drafted from the unrevised outline)."""
    ws = await demo_server.new_workspace()
    pid = await _paper(demo_server, ws, tmp_path)
    jid = (await demo_server.client.post(f"/api/workspaces/{ws}/papers/{pid}/write", json={})).json()["id"]
    q1 = await demo_server.wait_question(ws, limit_s=30)
    await demo_server.wait_state(ws, jid, "waiting_input", limit_s=30)
    r = await demo_server.client.post(
        f"/api/workspaces/{ws}/papers/{pid}/outline",
        json={"action": "confirm", "note": "but drop claim C1 and do not compare with baselines"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["confirmed"] is False and r.json()["answered_question"] == q1["id"]

    async def second_question() -> dict[str, Any]:
        import asyncio

        for _ in range(600):
            qs = [q for q in await demo_server.open_questions(ws) if q["id"] != q1["id"]]
            if qs:
                return qs[0]
            await asyncio.sleep(0.05)
        raise AssertionError("the change request was not applied: no second outline question")

    q2 = await second_question()
    await demo_server.wait_state(ws, jid, "waiting_input", limit_s=30)
    events = _events(Path(demo_server.ows(ws).workspace.root))
    assert len([e for e in events if e["type"] == "paper.outline_proposed"]) == 2
    assert not [e for e in events if e["type"] == "paper.section_written"]  # nothing drafted yet
    # a plain confirmation word in the note still confirms
    r = await demo_server.client.post(
        f"/api/workspaces/{ws}/papers/{pid}/outline", json={"action": "confirm", "note": "OK"}
    )
    assert (
        r.status_code == 200 and r.json()["confirmed"] is True and r.json()["answered_question"] == q2["id"]
    )
    final = await demo_server.wait_state(ws, jid, "completed", "failed", "paused", "cancelled", limit_s=90)
    assert final["state"] == "completed", final
    # with no question open, a confirmation with a change note has no job to revise it: refused
    r = await demo_server.client.post(
        f"/api/workspaces/{ws}/papers/{pid}/outline", json={"action": "confirm", "note": "drop C2"}
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "papers.outline_not_pending"


async def test_a_stopped_waiting_job_writes_report_and_progress_before_its_state(
    demo_server: Any, tmp_path: Path
) -> None:
    """ARCHITECTURE.md §6 also when the server stops a run that waits for the outline answer: the
    paused progress comes before ``paused`` (each pause), the report and the final progress before
    ``cancelled`` — also when a paused job is cancelled (cancelled at once by the request)."""
    ws = await demo_server.new_workspace()
    pid = await _paper(demo_server, ws, tmp_path)
    root = Path(demo_server.ows(ws).workspace.root)
    jid = (await demo_server.client.post(f"/api/workspaces/{ws}/papers/{pid}/write", json={})).json()["id"]
    await demo_server.wait_question(ws, limit_s=30)
    for _ in range(2):
        await demo_server.wait_state(ws, jid, "waiting_input", limit_s=30)
        n = len(_events(root))
        r = await demo_server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/pause")
        assert r.status_code in (200, 202), r.text
        paused = await demo_server.wait_state(ws, jid, "paused", limit_s=30)
        assert paused["progress"]["phase"] == "paused" and paused["progress"]["verdict"] == "paused", paused
        seq = _job_sequence(_events(root)[n:], jid)
        assert seq.index(("progress", "paused")) < seq.index(("state", "paused")), seq
        r = await demo_server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/resume")
        assert r.status_code in (200, 202), r.text
    await demo_server.wait_state(ws, jid, "waiting_input", limit_s=30)
    # cancel while it waits
    n = len(_events(root))
    r = await demo_server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/cancel")
    assert r.status_code in (200, 202), r.text
    final = await demo_server.wait_state(ws, jid, "cancelled", limit_s=30)
    assert final["has_report"] is True and final["progress"]["phase"] == "done", final
    seq = _job_sequence(_events(root)[n:], jid)
    cancelled = seq.index(("state", "cancelled"))
    assert seq.index(("report", "write")) < cancelled and seq.index(("progress", "done")) < cancelled, seq


async def test_a_paused_job_cancelled_at_once_is_reported_first(demo_server: Any, tmp_path: Path) -> None:
    ws = await demo_server.new_workspace()
    pid = await _paper(demo_server, ws, tmp_path)
    root = Path(demo_server.ows(ws).workspace.root)
    jid = (await demo_server.client.post(f"/api/workspaces/{ws}/papers/{pid}/write", json={})).json()["id"]
    await demo_server.wait_question(ws, limit_s=30)
    await demo_server.wait_state(ws, jid, "waiting_input", limit_s=30)
    await demo_server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/pause")
    await demo_server.wait_state(ws, jid, "paused", limit_s=30)
    n = len(_events(root))
    r = await demo_server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/cancel")
    assert r.status_code in (200, 202), r.text
    final = await demo_server.wait_state(ws, jid, "cancelled", limit_s=30)
    assert final["has_report"] is True and final["progress"]["phase"] == "done", final
    seq = _job_sequence(_events(root)[n:], jid)
    cancelled = seq.index(("state", "cancelled"))
    assert seq.index(("report", "write")) < cancelled and seq.index(("progress", "done")) < cancelled, seq


@pytest.mark.uses_tex
async def test_confirming_an_empty_outline_keeps_the_question_open(demo_server: Any, tmp_path: Path) -> None:
    """``outline.md`` emptied while the writing job waits for the confirmation (saved empty from the web,
    or cleared in an editor): "confirm" — through the outline route or the inbox — is refused before the
    answer is stored (409 ``no_outline``), so the question stays open, the job keeps waiting, and a
    confirmation after the outline is written again lets it finish."""
    ws = await demo_server.new_workspace()
    pid = await _paper(demo_server, ws, tmp_path)
    jid = (await demo_server.client.post(f"/api/workspaces/{ws}/papers/{pid}/write", json={})).json()["id"]
    q = await demo_server.wait_question(ws, limit_s=30)
    await demo_server.wait_state(ws, jid, "waiting_input", limit_s=30)
    base = f"/api/workspaces/{ws}/papers/{pid}"
    view = (await demo_server.client.get(f"{base}/outline")).json()
    proposal = view["markdown"]
    r = await demo_server.client.put(f"{base}/outline", json={"markdown": "", "sha256": view["sha256"]})
    assert r.status_code == 200, r.text
    r = await demo_server.client.post(f"{base}/outline", json={"action": "confirm"})
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "no_outline", r.text
    folder = Path(demo_server.ows(ws).workspace.root) / demo_server.ows(ws).papers.get(pid).dir
    (folder / "outline.md").write_text("\n\n", encoding="utf-8")  # cleared in an editor
    r = await demo_server.client.post(
        f"/api/workspaces/{ws}/questions/{q['id']}/answer",
        json={"answer": q["options"][0], "option_index": 0},
    )
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "no_outline", r.text
    assert [x["id"] for x in await demo_server.open_questions(ws)] == [q["id"]]  # not used up
    job = (await demo_server.client.get(f"/api/workspaces/{ws}/jobs/{jid}")).json()
    assert job["state"] == "waiting_input", job
    paper = (await demo_server.client.get(base)).json()
    assert paper["status"] == "outline_pending"
    # the author writes the outline again and confirms: the job continues and finishes
    (folder / "outline.md").write_text(proposal, encoding="utf-8")
    r = await demo_server.client.post(f"{base}/outline", json={"action": "confirm"})
    assert r.status_code == 200 and r.json()["confirmed"] is True and r.json()["answered_question"] == q["id"]
    final = await demo_server.wait_state(ws, jid, "completed", "failed", "paused", "cancelled", limit_s=90)
    assert final["state"] == "completed", final


async def test_waiting_outline_confirm_refuses_ban_and_missing_profile(
    demo_server: Any, tmp_path: Path
) -> None:
    """While a writing job waits for outline confirmation, a venue ban or a deleted profile file
    refuses confirmation on all paths (outline route, inbox, mark confirm-outline) without confirming
    the paper or closing the question; restoring the file lets confirmation succeed. Without a
    waiting job, confirming a user's own outline on a banning venue stays allowed."""
    from datetime import date

    from orange_core.venues.own import save_profile

    ws = await demo_server.new_workspace()
    ows = demo_server.ows(ws)
    for vid, allowed in (("venue/open", True), ("venue/strict", False)):
        save_profile(
            ows.venues,
            "workspace",
            {
                "id": vid,
                "kind": "venue",
                "name": vid,
                "venue_type": "journal",
                "scope": {"summary": "Scope."},
                "ai_policy": {"summary": "Policy.", "ai_text_allowed": allowed},
            },
            expected_revision=None,
            today=date(2026, 12, 29),
        )
    ows.venues.reload()
    open_file = ows.venues.layer_root("workspace") / "venue-open.yaml"
    open_yaml = open_file.read_text(encoding="utf-8")

    pid = await _paper(demo_server, ws, tmp_path)
    folder = Path(ows.workspace.root) / ows.papers.get(pid).dir
    toml_path = folder / "paper.toml"
    toml_base = toml_path.read_text(encoding="utf-8")
    toml_open = toml_base.replace(f'id = "{pid}"', f'id = "{pid}"\nvenue = "venue/open"', 1)
    toml_strict = toml_base.replace(f'id = "{pid}"', f'id = "{pid}"\nvenue = "venue/strict"', 1)
    toml_path.write_text(toml_open, encoding="utf-8")

    base = f"/api/workspaces/{ws}/papers/{pid}"
    jid = (await demo_server.client.post(f"{base}/write", json={})).json()["id"]
    q = await demo_server.wait_question(ws, limit_s=30)
    await demo_server.wait_state(ws, jid, "waiting_input", limit_s=30)

    # (a) venue changed to one that forbids AI text while waiting
    toml_path.write_text(toml_strict, encoding="utf-8")
    for req in (
        demo_server.client.post(f"{base}/outline", json={"action": "confirm"}),
        demo_server.client.post(f"{base}/outline", json={"action": "revise", "note": "shorter intro"}),
        demo_server.client.post(f"{base}/outline", json={"action": "confirm", "note": "drop C1"}),
        demo_server.client.post(
            f"/api/workspaces/{ws}/questions/{q['id']}/answer",
            json={"answer": q["options"][0], "option_index": 0},
        ),
        demo_server.client.post(
            f"/api/workspaces/{ws}/questions/{q['id']}/answer",
            json={"answer": f"{q['options'][1]} — shorter intro", "option_index": 1},
        ),
        demo_server.client.post(
            f"/api/workspaces/{ws}/questions/{q['id']}/answer",
            json={"answer": "please shorten the introduction"},
        ),
        demo_server.client.post(f"{base}/mark", json={"action": "confirm_outline"}),
    ):
        r = await req
        assert r.status_code == 422 and r.json()["error"]["code"] == "papers.ai_text_prohibited", r.text
        assert (await demo_server.client.get(base)).json()["status"] == "outline_pending"
        assert [x["id"] for x in await demo_server.open_questions(ws)] == [q["id"]]
        assert (await demo_server.client.get(f"/api/workspaces/{ws}/jobs/{jid}")).json()["state"] == "waiting_input"

    # (b) profile file deleted while waiting
    toml_path.write_text(toml_open, encoding="utf-8")
    open_file.unlink()
    for req in (
        demo_server.client.post(f"{base}/outline", json={"action": "confirm"}),
        demo_server.client.post(f"{base}/outline", json={"action": "revise", "note": "shorter intro"}),
        demo_server.client.post(
            f"/api/workspaces/{ws}/questions/{q['id']}/answer",
            json={"answer": q["options"][0], "option_index": 0},
        ),
        demo_server.client.post(
            f"/api/workspaces/{ws}/questions/{q['id']}/answer",
            json={"answer": f"{q['options'][1]} — shorter intro", "option_index": 1},
        ),
        demo_server.client.post(f"{base}/mark", json={"action": "confirm_outline"}),
    ):
        r = await req
        assert r.status_code == 422 and r.json()["error"]["code"] == "papers.venue_profile_missing", r.text
        assert (await demo_server.client.get(base)).json()["status"] == "outline_pending"
        assert [x["id"] for x in await demo_server.open_questions(ws)] == [q["id"]]
        assert (await demo_server.client.get(f"/api/workspaces/{ws}/jobs/{jid}")).json()["state"] == "waiting_input"

    # restoring the profile lets confirmation work and the job finish
    open_file.write_text(open_yaml, encoding="utf-8")
    r = await demo_server.client.post(f"{base}/outline", json={"action": "confirm"})
    assert r.status_code == 200 and r.json()["confirmed"] is True and r.json()["answered_question"] == q["id"]
    final = await demo_server.wait_state(ws, jid, "completed", "failed", "paused", "cancelled", limit_s=90)
    assert final["state"] == "completed", final

    # without a waiting job, confirming a user's own outline on a banning venue stays allowed
    r = await demo_server.client.post(
        f"/api/workspaces/{ws}/papers",
        json={"title": "Own text paper", "venue": "venue/strict", "authors": [{"name": "Ada Lovelace"}]},
    )
    assert r.status_code == 201, r.text
    own_pid = r.json()["id"]
    own_folder = Path(ows.workspace.root) / ows.papers.get(own_pid).dir
    (own_folder / "outline.md").write_text("# Outline\n\n## Introduction\nMy own plan.\n", encoding="utf-8")
    r = await demo_server.client.post(
        f"/api/workspaces/{ws}/papers/{own_pid}/mark", json={"action": "confirm_outline"}
    )
    assert r.status_code == 200 and r.json()["status"] == "outline_confirmed", r.text


async def test_writing_and_self_check_are_refused_without_the_template(demo_server: Any, tmp_path: Path) -> None:
    """Before a job exists, so before any model is paid; the paper itself still opens and names the template."""
    from orange_core.events import Actor, NewEvent

    ws = await demo_server.new_workspace()
    pid = await _paper(demo_server, ws, tmp_path)
    ows = demo_server.ows(ws)
    toml = Path(ows.workspace.root) / ows.papers.get(pid).dir / "paper.toml"
    toml.write_text(toml.read_text("utf-8").replace('template = "article-en"', 'template = "gone"'), encoding="utf-8")
    status = {"from": "draft", "to": "built", "action": "build"}
    ows.workspace.commit([NewEvent(type="paper.status_changed", actor=Actor.system("test"), subject=pid, data=status)])
    base = f"/api/workspaces/{ws}/papers/{pid}"
    for job in ("write", "review"):
        r = await demo_server.client.post(f"{base}/{job}", json={})
        assert r.status_code == 404 and r.json()["error"]["code"] == "papers.template_not_found", r.text
    jobs = (await demo_server.client.get(f"/api/workspaces/{ws}/jobs")).json()["items"]
    assert [j for j in jobs if j["kind"] in ("write", "review")] == []
    assert (await demo_server.client.get(base)).status_code == 200
    gates = (await demo_server.client.get(f"{base}/gates")).json()["items"]
    assert {"gate": "template_missing", "items": ["gone"]} in gates
