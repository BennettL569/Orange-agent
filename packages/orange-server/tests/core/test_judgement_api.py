"""The blind rating, ``GET …/judgement``, "do not pass on" and the question whose an imported project's opinions
are."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from orange_core.archive import export_workspace, import_workspace
from orange_core.events import Actor
from orange_core.explore.jobs import JobService
from orange_core.explore.judgement import researcher_notes
from orange_core.points import PointService, card_digest
from orange_core.workspace import init_workspace


def _archived(api: Any, ws: str, title: str, reason: str | None) -> str:
    point = api.post(f"/api/workspaces/{ws}/points", {"idea": title}).json()
    body = {"revision": point["revision"], "reason": reason}
    response = api.post(f"/api/workspaces/{ws}/points/{point['id']}/archive", body)
    assert response.status_code == 200, response.text
    return point["id"]


def test_what_is_passed_on_and_what_is_not(api: Any, ws_id: str, ow: Any, err: Any) -> None:
    from orange_core.clock import utcnow

    url = f"/api/workspaces/{ws_id}/judgement"
    excluded = {"not_blind": 0, "older_rubric": 0, "other_target": 0}
    assert api.get(url).json() == {
        "enabled": True, "passed_on": {"lines": [], "count": 0, "left_out": 0}, "withheld": [], "imported": None,
        "ratings": [], "table": {"target": None, "n": 0, "rows": [], "excluded": excluded},
    }  # fmt: skip
    api.patch(f"/api/workspaces/{ws_id}/config", {"points": {"verify_mode": "manual"}})
    first = _archived(api, ws_id, "First idea", "Already done by others")
    second = _archived(api, ws_id, "Second idea", "Not my direction")
    _archived(api, ws_id, "Third idea", None)

    view = api.get(url).json()
    assert [line["ids"] for line in view["passed_on"]["lines"]] == [[second], [first]]
    assert view["passed_on"]["count"] == 2 and view["imported"] is None
    sent = researcher_notes(ow.workspace.state, utcnow()).text
    assert "\n".join(line["text"] for line in view["passed_on"]["lines"]) == sent

    view = api.post(f"{url}:withhold", {"ids": [first], "withheld": True}).json()
    assert [line["ids"] for line in view["passed_on"]["lines"]] == [[second]]
    assert [line["ids"] for line in view["withheld"]] == [[first]]
    assert "Already done by others" in view["withheld"][0]["text"]
    detail = api.get(f"/api/workspaces/{ws_id}/points/{first}").json()
    assert detail["note_withheld"] is True and detail["archive_reason"] == "Already done by others"
    event = [e for e in ow.workspace.events.iter_events() if e.type == "point.note_withheld"][-1]
    assert event.actor.kind == "user" and event.actor.id == "cli"
    assert api.post(f"{url}:withhold", {"ids": [first], "withheld": False}).json()["withheld"] == []

    err(api.post(f"{url}:withhold", {"ids": ["P0099"], "withheld": True}), 404, "point.not_found")
    for bad in ({"ids": [], "withheld": True}, {"ids": [first]}, {"ids": [first], "withheld": "yes"}):
        assert api.post(f"{url}:withhold", bad).status_code == 422
    # nothing to answer in a project that was not imported
    assert api.post(f"{url}:claim", {"mine": False}).json()["imported"] is None
    assert api.post(f"{url}:claim", {}).status_code == 422

    api.patch(f"/api/workspaces/{ws_id}/config", {"explore": {"use_my_reasons": False}})
    view = api.get(url).json()
    assert view["enabled"] is False and view["passed_on"]["count"] == 2


def test_whose_the_imported_reasons_are(api: Any, tmp_path: Path) -> None:
    theirs = init_workspace(tmp_path / "theirs", name="theirs", git=False, register=False)
    points = PointService(theirs)
    rated = points.create_candidate(title="Rated", problem="p", hypothesis="h")
    points.rate(rated.id, "worth", digest=card_digest(rated), seen_before=True, reason="a colleague's praise")
    points.archive(points.create_candidate(title="Theirs", problem="p", hypothesis="h").id, "a colleague's reason", actor=Actor.user())
    theirs.close()
    export_workspace(tmp_path / "theirs", tmp_path / "a.orange.zip")
    import_workspace(tmp_path / "a.orange.zip", tmp_path / "mine")
    opened = api.post("/api/workspaces", {"path": str(tmp_path / "mine")})
    assert opened.status_code in (200, 201), opened.text
    base = f"/api/workspaces/{opened.json()['id']}"
    url = f"{base}/judgement"

    def ratings() -> list[str]:
        return [r["reason"] for r in api.get(f"{base}/points/{rated.id}").json()["ratings"]]

    view = api.get(url).json()
    assert view["imported"] == {"ratings": 1, "reasons": 1, "mine": None} and view["passed_on"]["count"] == 0
    assert ratings() == []  # a page would show it as "your rating"
    view = api.post(f"{url}:claim", {"mine": True}).json()
    assert view["imported"] == {"ratings": 1, "reasons": 1, "mine": True} and view["passed_on"]["count"] == 2
    assert ratings() == ["a colleague's praise"]
    view = api.post(f"{url}:claim", {"mine": False}).json()
    assert view["imported"] == {"ratings": 1, "reasons": 1, "mine": False} and view["passed_on"]["count"] == 0
    assert ratings() == []


# --- the blind rating ------------------------------------------------------------------------------


def _explored(ow: Any, count: int) -> list[str]:
    """An exploration that is over and left ``count`` scored candidates."""
    jobs, points, system = JobService(ow.workspace), PointService(ow.workspace), Actor.system("explore")
    job = jobs.create("explore", {}, actor=Actor.user())
    judges = [{"model": f"{f}:m", "family": f, "value": 3.5} for f in "abc"]
    scores = {d: {"value": 3.5, "evidence": ["doi:10.1/x"], "judges": judges} for d in "NSFVC"}
    pids = [
        points.create_candidate(title=f"Idea {n}", problem="p", hypothesis="h", scores=scores, idem=f"{job.id}:{n}").id
        for n in range(count)
    ]
    for state in ("running", "completed"):
        jobs.set_state(job.id, state, actor=system)
    return pids


def test_blind_rating(api: Any, ws_id: str, ow: Any, err: Any) -> None:
    url = f"/api/workspaces/{ws_id}"
    nothing = {
        "job_id": None, "done": 0, "size": 0, "pid": None, "digest": None, "ticket": None, "card": None,
        "score_seen": None, "seen_on": None,
    }  # fmt: skip
    assert api.get(f"{url}/ratings/next").json() == nothing
    pids = _explored(ow, 3)
    todo = api.get(f"{url}/ratings/next").json()
    assert todo["pid"] in pids and (todo["job_id"], todo["done"], todo["size"]) == ("J0001", 0, 3)
    assert set(todo["card"]) == {
        "title", "problem", "hypothesis", "motivation", "claimed_delta", "method", "mve_plan", "datasets", "compute",
        "closest_work",
    }  # fmt: skip
    for word in ("score", "conclusion", "candidate", "70"):
        assert word not in str(todo["card"])

    rating = f"{url}/points/{todo['pid']}/rating"
    body = {"answer": "not_worth", "reason": "only a benchmark", "digest": todo["digest"], "ticket": todo["ticket"]}
    assert api.post(rating, body).status_code == 422  # whether the score was seen must be said
    for bad in ({"seen_before": None}, {"seen_before": "no"}, {"answer": "maybe"}, {"reason": "x" * 301}, {"known_work": "x" * 201}):
        assert api.post(rating, {"seen_before": False, **body, **bad}).status_code == 422
    body["seen_before"] = False
    err(api.post(rating, {**body, "digest": "another"}), 409, "point.rating_changed")
    saved = api.post(rating, body, headers={"X-Orange-Client": "web"})
    assert saved.status_code == 200, saved.text
    answer = saved.json()
    assert (answer["rating"]["answer"], answer["rating"]["not_blind"]) == ("not_worth", None)
    assert answer["rating"]["actor"] == {"kind": "user", "id": "web"}
    orange = answer["orange"]
    assert (orange["conclusion"], orange["composite"], orange["checked"]) == ("recommend", 70, False)
    assert orange["defect"] is None and orange["closest_work"] is None
    point = {"id": todo["pid"], "title": todo["card"]["title"], "revision": 2, "status": "candidate", "note_withheld": False}
    assert answer["point"] == point
    seq = ow.workspace.events.last_seq
    assert api.post(rating, body).json() == answer and ow.workspace.events.last_seq == seq  # sent twice

    detail = api.get(f"{url}/points/{todo['pid']}").json()
    assert detail["ratings"] == [answer["rating"]] and detail["card_digest"] == todo["digest"]
    assert detail["archived_by_user"] is False
    view = api.get(f"{url}/judgement").json()
    assert view["ratings"] == [
        {"id": todo["pid"], "title": todo["card"]["title"], "changed": False, "rating": answer["rating"]}
    ]
    row = {"checked": False, "conclusion": "recommend", "worth": 0, "not_worth": 1, "unsure": 0}
    assert view["table"]["rows"] == [row] and view["passed_on"]["lines"][0]["source"] == "rating"

    after = api.get(f"{url}/ratings/next").json()
    assert after["done"] == 1 and after["pid"] != todo["pid"]
    after = api.post(f"{url}/ratings:skip", {"pid": after["pid"]}, headers={"X-Orange-Client": "web"}).json()
    (skipped,) = [e for e in ow.workspace.events.iter_events() if e.type == "point.rating_skipped"]
    assert skipped.actor.id == "web"
    assert after["done"] == 2 and after["pid"] is not None
    after = api.post(f"{url}/ratings:skip", {"rest": True, "job_id": "J0000"}).json()
    assert after["pid"] is not None  # "enough" for another set
    after = api.post(f"{url}/ratings:skip", {"rest": True, "job_id": "J0001"}).json()
    assert (after["pid"], after["done"], after["size"]) == (None, 3, 3)
    for bad in ({}, {"rest": False}, {"pid": pids[0], "rest": True}):
        assert api.post(f"{url}/ratings:skip", bad).status_code == 422
    err(api.post(f"{url}/ratings:skip", {"pid": "P0099"}), 404, "point.not_found")


def test_a_restart_does_not_forget_what_was_shown(
    api: Any, ws_id: str, ow: Any, state: Any, tmp_path: Path, orange_home: Path, monkeypatch: Any
) -> None:
    """The browser cannot keep it: a restarted server has another port."""
    url = f"/api/workspaces/{ws_id}"
    first, second = _explored(ow, 2)
    todo = api.get(f"{url}/ratings/next").json()
    assert (todo["score_seen"], todo["seen_on"]) == ("no", None)
    seq = ow.workspace.events.last_seq
    for bad in ({}, {"ids": []}, {"ids": "P0001"}):
        assert api.post(f"{url}/ratings:seen", bad).status_code == 422
    with monkeypatch.context() as patch:
        patch.setattr(ow.workspace, "read_only_reason", "events")  # looking at a score changes no project
        assert api.post(f"{url}/ratings:seen", {"ids": [first, second, "P0099", "../x"]}).status_code == 204
    assert ow.workspace.events.last_seq == seq and not list((tmp_path / "proj").rglob("scores-seen*"))
    kept = json.loads((orange_home / "scores-seen" / f"{ws_id}.json").read_text())
    assert set(kept["seen"]) == {first, second}

    state.workspaces.close_all()
    assert api.post("/api/workspaces", {"path": str(tmp_path / "proj")}).status_code in (200, 201)
    again = api.get(f"{url}/ratings/next").json()
    assert again["pid"] == todo["pid"] and again["score_seen"] == "yes"
    assert datetime.fromisoformat(again["seen_on"]) == datetime.fromisoformat(kept["seen"][todo["pid"]])


def test_what_was_shown_before_the_record_is_not_known(api: Any, tmp_path: Path) -> None:
    """A project from before an upgrade, or from somebody else: Orange says so and the page asks."""
    from types import SimpleNamespace

    with init_workspace(tmp_path / "old", name="old", git=False, register=False) as ws:
        _explored(SimpleNamespace(workspace=ws), 1)
    opened = api.post("/api/workspaces", {"path": str(tmp_path / "old")}).json()
    url = f"/api/workspaces/{opened['id']}"
    assert api.get(f"{url}/ratings/next").json()["score_seen"] == "unknown"
    api.post(f"{url}/ratings:seen", {"ids": ["P0001"]})
    assert api.get(f"{url}/ratings/next").json()["score_seen"] == "yes"


def test_a_new_target_leaves_the_set_open(api: Any, ws_id: str, ow: Any) -> None:
    """The conclusions are computed anew in the user's name; the user has still not touched a point."""
    url = f"/api/workspaces/{ws_id}"
    for pid in _explored(ow, 3):  # the venue weighs novelty differently, so the composite score moves
        judges = [{"model": f"{f}:m", "family": f, "value": 2} for f in "abc"]
        novelty = {"value": 2, "evidence": ["doi:10.1/x"], "judges": judges}
        PointService(ow.workspace).record_scores(pid, {"N": novelty}, actor=Actor.agent("judge"))
    todo = api.get(f"{url}/ratings/next").json()
    target = {"venues": {"targets": [{"id": "tier/ccf-a-ai-ml-conf", "priority": "primary"}]}}
    assert api.patch(f"{url}/config", target, headers={"X-Orange-Client": "web"}).status_code == 200
    concluded = [e for e in ow.workspace.events.iter_events() if e.type == "point.concluded"]
    assert {e.actor.kind for e in concluded if e.subject == todo["pid"]} == {"user"}
    assert api.get(f"{url}/ratings/next").json() == todo
    body = {"answer": "worth", "digest": todo["digest"], "ticket": todo["ticket"], "seen_before": False}
    answer = api.post(f"{url}/points/{todo['pid']}/rating", body).json()
    assert answer["rating"]["not_blind"] is None and answer["orange"]["target"] == "tier/ccf-a-ai-ml-conf"


def test_rating_from_the_point_page_is_not_blind(api: Any, ws_id: str, ow: Any, err: Any) -> None:
    url = f"/api/workspaces/{ws_id}/points"
    (pid,) = _explored(ow, 1)
    digest = api.get(f"{url}/{pid}").json()["card_digest"]
    body = {"answer": "worth", "digest": digest, "seen_before": False}
    assert api.post(f"{url}/{pid}/rating", body).json()["rating"]["not_blind"] == "picked"
    err(api.post(f"{url}/P0099/rating", body), 404, "point.not_found")
    draft = PointService(ow.workspace).add_user_point("mine", draft=True)
    err(api.post(f"{url}/{draft.id}/rating", {**body, "digest": card_digest(draft)}), 409, "point.rating_refused")


def test_an_answer_says_whether_its_words_are_held_back(api: Any, ws_id: str, ow: Any) -> None:
    url = f"/api/workspaces/{ws_id}"
    (pid,) = _explored(ow, 1)
    digest = api.get(f"{url}/points/{pid}").json()["card_digest"]
    body = {"answer": "worth", "digest": digest, "seen_before": True, "reason": "not public yet"}
    api.post(f"{url}/points/{pid}/rating", body)
    api.post(f"{url}/judgement:withhold", {"ids": [pid], "withheld": True})
    for change, withheld in (({"known_work": "Smith 2025"}, True), ({"reason": "cheap"}, False)):
        answer = api.post(f"{url}/points/{pid}/rating", {**body, **change}).json()
        detail = api.get(f"{url}/points/{pid}").json()
        assert answer["point"]["note_withheld"] is detail["note_withheld"] is withheld and "held_back" not in detail
        lines = api.get(f"{url}/judgement").json()["passed_on"]["lines"]
        assert ("not public yet" in str(lines), len(lines)) == (False, 0 if withheld else 1)


def test_archived_by_orange_and_not_wanted_by_the_user(api: Any, ws_id: str, ow: Any) -> None:
    """The page says of such a point that reworded versions stay away too: the same rule as the prompt's."""
    (pid,) = _explored(ow, 1)
    points = PointService(ow.workspace)
    points.archive(pid, "aged_out", negative_memory=True, actor=Actor.system("explore"))
    url = f"/api/workspaces/{ws_id}/points/{pid}"
    detail = api.get(url).json()
    assert detail["archived_by_user"] is False
    api.post(f"{url}/rating", {"answer": "not_worth", "digest": detail["card_digest"], "seen_before": True})
    assert api.get(url).json()["archived_by_user"] is points.negative_memory()[0].by_user is True


def test_the_page_learns_which_sentence_is_the_present_one(api: Any, ws_id: str, ow: Any) -> None:
    """Of a reason for archiving and a reason of a rating the newer one is passed on, or held back."""
    (pid,) = _explored(ow, 1)
    url = f"/api/workspaces/{ws_id}/points/{pid}"

    def rate(**words: str) -> None:
        digest = api.get(url).json()["card_digest"]
        response = api.post(f"{url}/rating", {"answer": "not_worth", "digest": digest, "seen_before": True, **words})
        assert response.status_code == 200, response.text

    def source() -> str | None:
        source = api.get(url).json()["note_source"]
        lines = api.get(f"/api/workspaces/{ws_id}/judgement").json()["passed_on"]["lines"]
        assert [line["source"] for line in lines] == ([source] if source else [])
        return source

    assert source() is None
    rate()
    assert source() is None  # an answer alone is no sentence
    rate(known_work="Smith 2024")
    assert source() == "rating"
    api.post(f"{url}/archive", {"revision": api.get(url).json()["revision"], "reason": "too small"})
    assert source() == "archive"
    rate(known_work="Jones 2025")
    assert source() == "archive"  # a named work is no reason: the one for archiving is still the newest
    rate(reason="done before")
    assert source() == "rating"
