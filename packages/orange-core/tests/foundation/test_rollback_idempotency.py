"""Idempotency keys after a rollback (``orange_core.events.rollback``, ``EventStore``, plan §8 Q17).

A key that only events voided by the last rollback used is free again; ``budget.*`` ledger events keep
their keys (money spent stays spent).
"""

from __future__ import annotations

import shutil

import pytest
from orange_core.events import Actor, NewEvent
from orange_core.events.rollback import ROLLED_BACK, effective_ranges_at, idem_survives_rollback
from orange_core.events.store import EventStore

USER = Actor.user("cli")


def _event(idem: str | None, kind: str = "test.thing", **data) -> NewEvent:
    return NewEvent(type=kind, actor=USER, subject="X", data=data, idem=idem)


def _rollback(store: EventStore, to_seq: int) -> int:
    effective = effective_ranges_at(store.rollbacks(), to_seq)
    [event] = store.append(
        [
            NewEvent(
                type=ROLLED_BACK,
                actor=USER,
                subject="ws",
                data={
                    "to_commit": "c" * 40,
                    "to_seq": to_seq,
                    "before_commit": "b" * 40,
                    "effective": effective,
                },
            )
        ]
    )
    return event.seq


def test_idem_survives_rollback_only_for_the_budget_ledger():
    assert idem_survives_rollback("budget.charged")
    assert idem_survives_rollback("budget.raised")
    assert not idem_survives_rollback("question.answered")
    assert not idem_survives_rollback("point.created")


def test_a_voided_key_is_free_again(tmp_path):
    store = EventStore(tmp_path / "events")
    [base] = store.append([_event(None, n=0)])
    [first] = store.append([_event("answer:Q1:scope", n=1)])
    assert store.get_by_idem("answer:Q1:scope").seq == first.seq
    # before the rollback the key is used: the earlier event is returned
    [same] = store.append([_event("answer:Q1:scope", n=99)])
    assert same.seq == first.seq and same.data == {"n": 1}

    rb1 = _rollback(store, base.seq)
    assert store.get_by_idem("answer:Q1:scope") is None
    [second] = store.append([_event("answer:Q1:scope", n=2)])
    assert second.seq > rb1 and second.data == {"n": 2}
    assert store.get_by_idem("answer:Q1:scope").seq == second.seq
    # within one batch the key is written once
    batch = store.append([_event("k2", n=3), _event("k2", n=4)])
    assert batch[0].seq == batch[1].seq

    # a rollback to a version where the first event was in effect brings it back
    _rollback(store, first.seq)
    assert store.get_by_idem("answer:Q1:scope").seq == first.seq
    [again] = store.append([_event("answer:Q1:scope", n=5)])
    assert again.seq == first.seq

    # the index rebuilt from disk gives the same answers
    fresh = EventStore(tmp_path / "events")
    assert fresh.get_by_idem("answer:Q1:scope").seq == first.seq
    assert fresh.get_by_idem("k2") is None


def test_budget_ledger_keys_survive_a_rollback(tmp_path):
    store = EventStore(tmp_path / "events")
    [base] = store.append([_event(None)])
    [charge] = store.append(
        [_event("charge:abc", "budget.charged", usd=1, role="explorer", model="test:model")]
    )
    _rollback(store, base.seq)
    assert store.get_by_idem("charge:abc").seq == charge.seq
    [again] = store.append(
        [_event("charge:abc", "budget.charged", usd=1, role="explorer", model="test:model")]
    )
    assert again.seq == charge.seq
    assert EventStore(tmp_path / "events").get_by_idem("charge:abc").seq == charge.seq


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
@pytest.mark.parametrize("strict", [True, False])
def test_answering_a_reopened_question_again_after_a_rollback(tmp_path, orange_home, strict):
    """The main use of a rollback: "I answered wrongly, go back" - the new answer must take effect."""
    from orange_core.explore.direction import DirectionService
    from orange_core.history import list_snapshots, rollback
    from orange_core.questions import QuestionService
    from orange_core.snapshots import snapshot
    from orange_core.workspace import init_workspace, open_workspace

    ws = init_workspace(tmp_path / "ws", name="H", git=True, strict_reducers=strict)
    direction = DirectionService(ws)
    view = direction.set_text("medical imaging", expected_revision=0, actor=USER)
    subs = [
        {"title": "Alpha", "summary": "a", "heat": "high", "key_works": []},
        {"title": "Beta", "summary": "b", "heat": "low", "key_works": []},
    ]
    recorded = direction.record_scan(
        subs,
        text_sha256=view.text_sha256 or "",
        job_id=None,
        queries=["q"],
        works=[],
        dropped_keys=[],
        overview="o",
        locale="en",
        idem="scan-1",
    )
    qid = recorded["question_id"]
    assert snapshot(ws.root, "Orange snapshot: research direction set") == "committed"
    _, entries, _ = list_snapshots(ws.root)
    version = entries[0].commit
    answered = QuestionService(ws).answer(qid, "1", actor=Actor.user("web"))
    first = direction.apply_answer(answered, locale="en")
    assert len(first["selected"]) == 1 and direction.get().selected == first["selected"]
    snapshot(ws.root, "Orange snapshot: answered")
    rollback(ws, version)
    ws.close()

    ws = open_workspace(tmp_path / "ws", register=False, strict_reducers=strict)
    try:
        direction = DirectionService(ws)
        questions = QuestionService(ws)
        assert questions.get(qid).status == "open" and direction.get().selected == []
        answered = questions.answer(qid, "2", actor=Actor.user("web"))
        second = direction.apply_answer(answered, locale="en")
        assert second["selected"] != first["selected"] and len(second["selected"]) == 1
        assert direction.get().selected == second["selected"]
        assert questions.get(qid).status != "open"
    finally:
        ws.close()
    # a replay from scratch agrees
    again = open_workspace(tmp_path / "ws", register=False, strict_reducers=strict)
    try:
        assert DirectionService(again).get().selected == second["selected"]
    finally:
        again.close()
